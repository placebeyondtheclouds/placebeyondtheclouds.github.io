#!/usr/bin/env python3
"""Self-contained PyTorch CUDA tensor-core benchmark for verifying gpu_unlock.

Tests BF16/FP16 (FP32 accumulation), TF32, FP32 control GEMMs, and BF16 causal
SDPA on each selected GPU, printing results and saving a text report.
"""

from __future__ import annotations

import argparse
import datetime as dt
import platform
import shutil
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Benchmark Tensor Core throughput (FP32 accumulation) to verify gpu_unlock."
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output report path (default: gpu-unlock-bench-<host>-[<label>-]<timestamp>.txt)",
    )
    parser.add_argument(
        "--label",
        type=str,
        default="",
        help="Optional run tag included in report header and default filename (e.g. before, after)",
    )
    parser.add_argument(
        "--gpus",
        type=str,
        default="",
        help="Comma-separated CUDA device indices to benchmark (default: all visible GPUs)",
    )
    parser.add_argument(
        "--warmup",
        type=int,
        default=15,
        help="Warmup iterations per test (default: 15)",
    )
    parser.add_argument(
        "--iters",
        type=int,
        default=60,
        help="Timed iterations per test (default: 60)",
    )
    parser.add_argument(
        "--max-util",
        type=int,
        default=0,
        help="Maximum allowed GPU utilization %% before skipping a GPU (default: 0)",
    )
    parser.add_argument(
        "--min-free-mib",
        type=int,
        default=3072,
        help="Minimum required free VRAM in MiB before running on a GPU (default: 3072)",
    )
    parser.add_argument(
        "--load-samples",
        type=int,
        default=2,
        help="Number of nvidia-smi load samples (0.5 s apart) per GPU (default: 2)",
    )
    return parser.parse_args()


def query_smi_gpus() -> list[dict[str, str]]:
    out = run_cmd([
        "nvidia-smi",
        "--query-gpu=index,uuid,pci.bus_id,utilization.gpu,memory.free,memory.used,memory.total",
        "--format=csv,noheader,nounits",
    ])
    if not out:
        return []
    rows: list[dict[str, str]] = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 7:
            rows.append({
                "index": parts[0],
                "uuid": parts[1],
                "pci_bus_id": parts[2],
                "util": parts[3],
                "mem_free": parts[4],
                "mem_used": parts[5],
                "mem_total": parts[6],
            })
    return rows


def resolve_smi_id(props, idx: int, smi_rows: list[dict[str, str]]) -> str | None:
    if not smi_rows:
        return None
    raw_uuid = getattr(props, "uuid", None)
    if raw_uuid is not None:
        uuid_str = str(raw_uuid)
        candidates = {uuid_str.lower(), f"gpu-{uuid_str}".lower()}
        for row in smi_rows:
            if row["uuid"].lower() in candidates:
                return row["uuid"]
    for row in smi_rows:
        if row["index"] == str(idx):
            return row["index"]
    return None


def sample_gpu_state(smi_id: str, samples: int) -> tuple[int | None, int | None]:
    max_util: int | None = None
    min_free: int | None = None
    for s in range(samples):
        if s > 0:
            time.sleep(0.5)
        out = run_cmd([
            "nvidia-smi",
            f"--id={smi_id}",
            "--query-gpu=utilization.gpu,memory.free",
            "--format=csv,noheader,nounits",
        ])
        if not out:
            continue
        parts = [p.strip() for p in out.splitlines()[0].split(",")]
        if len(parts) != 2:
            continue
        try:
            util = int(parts[0])
            free_mib = int(parts[1])
        except ValueError:
            continue
        max_util = util if max_util is None else max(max_util, util)
        min_free = free_mib if min_free is None else min(min_free, free_mib)
    return max_util, min_free


def run_cmd(cmd: list[str]) -> str | None:
    if not shutil.which(cmd[0]):
        return None
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
        return res.stdout.strip() if res.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def main() -> int:
    args = parse_args()
    if args.warmup < 0 or args.iters <= 0:
        print("ERROR: --warmup must be >= 0 and --iters must be > 0", file=sys.stderr)
        return 2
    if args.max_util < 0 or args.min_free_mib <= 0 or args.load_samples < 1:
        print(
            "ERROR: --max-util must be >= 0, --min-free-mib must be > 0, and --load-samples must be >= 1",
            file=sys.stderr,
        )
        return 2

    try:
        import torch
        import torch.nn.functional as F
    except ImportError as exc:
        print(f"ERROR: PyTorch is required ({exc})", file=sys.stderr)
        return 1

    if not torch.cuda.is_available():
        print("ERROR: CUDA is not available in this PyTorch environment.", file=sys.stderr)
        return 1

    device_count = torch.cuda.device_count()
    if args.gpus.strip():
        try:
            gpu_indices = [int(x.strip()) for x in args.gpus.split(",") if x.strip() != ""]
        except ValueError:
            print(f"ERROR: Invalid --gpus list: {args.gpus!r}", file=sys.stderr)
            return 2
        for idx in gpu_indices:
            if idx < 0 or idx >= device_count:
                print(
                    f"ERROR: GPU index {idx} out of range (0..{device_count - 1})",
                    file=sys.stderr,
                )
                return 2
    else:
        gpu_indices = list(range(device_count))

    now = dt.datetime.now().astimezone()
    host = socket.gethostname().split(".")[0]
    ts = now.strftime("%Y%m%d-%H%M%S")
    label_part = f"{args.label.strip()}-" if args.label.strip() else ""
    out_path = args.out or Path(f"gpu-unlock-bench-{host}-{label_part}{ts}.txt")

    lines: list[str] = []

    def emit(text: str = "") -> None:
        print(text, flush=True)
        lines.append(text)

    emit("=== gpu_unlock Tensor Core Benchmark ===")
    emit(f"Timestamp: {now.isoformat(timespec='seconds')}")
    emit(f"Host:      {socket.getfqdn()}")
    if args.label.strip():
        emit(f"Label:     {args.label.strip()}")
    emit(f"Python:    {platform.python_version()}")
    emit(f"PyTorch:   {torch.__version__}")
    emit(f"CUDA:      {torch.version.cuda}")
    emit(f"cuDNN:     {torch.backends.cudnn.version() if torch.backends.cudnn.is_available() else 'n/a'}")
    cublas_info = getattr(torch._C, "_cuda_getCurrentBlasHandle", None)
    if cublas_info is not None:
        emit(f"cuBLAS:    available (preferred={torch.backends.cuda.preferred_blas_library()})")
    emit(f"Warmup:    {args.warmup}   Iters: {args.iters}")
    emit(f"Guards:    max_util={args.max_util}%   min_free={args.min_free_mib} MiB   load_samples={args.load_samples}")

    smi_rows = query_smi_gpus()
    smi_summary = run_cmd([
        "nvidia-smi",
        "--query-gpu=index,driver_version,name,pci.bus_id,power.limit,power.draw,temperature.gpu,memory.used,memory.total,utilization.gpu",
        "--format=csv",
    ])
    if smi_summary:
        emit("\n--- nvidia-smi (pre-run) ---")
        emit(smi_summary)

    def bench_op(fn, flops: float) -> tuple[float, float, float]:
        for _ in range(args.warmup):
            fn()
        torch.cuda.synchronize()
        times_ms: list[float] = []
        for _ in range(args.iters):
            start = torch.cuda.Event(enable_timing=True)
            end = torch.cuda.Event(enable_timing=True)
            start.record()
            fn()
            end.record()
            end.synchronize()
            times_ms.append(start.elapsed_time(end))
        med_ms = statistics.median(times_ms)
        mean_ms = statistics.fmean(times_ms)
        tflops = flops / (med_ms * 1e-3) / 1e12
        return med_ms, mean_ms, tflops

    benchmarked = 0
    skipped = 0

    for idx in gpu_indices:
        props = torch.cuda.get_device_properties(idx)
        emit(
            f"\n--- GPU {idx}: {props.name} "
            f"(CC {props.major}.{props.minor}, {props.multi_processor_count} SMs, "
            f"{props.total_memory // (1024 ** 2)} MiB) ---"
        )

        # Pre-run load & free VRAM guard (uses nvidia-smi before creating a CUDA context).
        smi_id = resolve_smi_id(props, idx, smi_rows)
        observed_util: int | None = None
        free_mib: int | None = None
        if smi_id is not None:
            observed_util, free_mib = sample_gpu_state(smi_id, args.load_samples)
        if free_mib is None:
            if smi_id is None:
                emit("Note: nvidia-smi unavailable; cannot check GPU utilization, checking free VRAM via CUDA.")
            free_bytes, _ = torch.cuda.mem_get_info(idx)
            free_mib = free_bytes // (1024 ** 2)

        if observed_util is not None and observed_util > args.max_util:
            emit(f"SKIPPED (under load: util={observed_util}% > max {args.max_util}%, free={free_mib} MiB)")
            skipped += 1
            continue
        if free_mib < args.min_free_mib:
            emit(f"SKIPPED (insufficient free VRAM: {free_mib} MiB < {args.min_free_mib} MiB required)")
            skipped += 1
            continue

        util_str = f"{observed_util}%" if observed_util is not None else "n/a"
        emit(f"Pre-check OK (util={util_str}, free={free_mib} MiB)")
        torch.cuda.set_device(idx)
        emit(f"{'Test':<34} {'Median (ms)':>12} {'Mean (ms)':>12} {'TFLOPS':>10}")
        emit("-" * 71)

        # Save backend matmul flags so each test explicitly sets what it needs.
        orig_tf32 = torch.backends.cuda.matmul.allow_tf32
        orig_bf16_red = torch.backends.cuda.matmul.allow_bf16_reduced_precision_reduction
        orig_fp16_red = torch.backends.cuda.matmul.allow_fp16_reduced_precision_reduction

        try:
            gemm_specs = [
                ("BF16 GEMM 4096 (FP32 accum)", 4096, torch.bfloat16, False, False, False),
                ("BF16 GEMM 8192 (FP32 accum)", 8192, torch.bfloat16, False, False, False),
                ("FP16 GEMM 4096 (FP32 accum)", 4096, torch.float16, False, False, False),
                ("FP16 GEMM 8192 (FP32 accum)", 8192, torch.float16, False, False, False),
                ("TF32 GEMM 4096", 4096, torch.float32, True, False, False),
                ("TF32 GEMM 8192", 8192, torch.float32, True, False, False),
                ("FP32 GEMM 4096 (control)", 4096, torch.float32, False, False, False),
            ]
            for name, n, dtype, allow_tf32, bf16_red, fp16_red in gemm_specs:
                torch.backends.cuda.matmul.allow_tf32 = allow_tf32
                torch.backends.cuda.matmul.allow_bf16_reduced_precision_reduction = bf16_red
                torch.backends.cuda.matmul.allow_fp16_reduced_precision_reduction = fp16_red
                a = torch.randn((n, n), device=f"cuda:{idx}", dtype=dtype)
                b = torch.randn((n, n), device=f"cuda:{idx}", dtype=dtype)
                flops = 2.0 * (n ** 3)
                med_ms, mean_ms, tflops = bench_op(lambda: torch.matmul(a, b), flops)
                emit(f"{name:<34} {med_ms:>12.3f} {mean_ms:>12.3f} {tflops:>10.2f}")
                del a, b

            # BF16 causal SDPA (FlashAttention / Tensor Core attention)
            torch.backends.cuda.matmul.allow_bf16_reduced_precision_reduction = False
            b_sz, heads, seq_len, head_dim = 4, 32, 2048, 128
            q = torch.randn((b_sz, heads, seq_len, head_dim), device=f"cuda:{idx}", dtype=torch.bfloat16)
            k = torch.randn((b_sz, heads, seq_len, head_dim), device=f"cuda:{idx}", dtype=torch.bfloat16)
            v = torch.randn((b_sz, heads, seq_len, head_dim), device=f"cuda:{idx}", dtype=torch.bfloat16)
            sdpa_flops = 2.0 * b_sz * heads * seq_len * seq_len * head_dim
            med_ms, mean_ms, tflops = bench_op(
                lambda: F.scaled_dot_product_attention(q, k, v, is_causal=True),
                sdpa_flops,
            )
            emit(f"{'BF16 Causal SDPA 4x32x2048x128':<34} {med_ms:>12.3f} {mean_ms:>12.3f} {tflops:>10.2f}")
            del q, k, v
        finally:
            torch.backends.cuda.matmul.allow_tf32 = orig_tf32
            torch.backends.cuda.matmul.allow_bf16_reduced_precision_reduction = orig_bf16_red
            torch.backends.cuda.matmul.allow_fp16_reduced_precision_reduction = orig_fp16_red
            torch.cuda.empty_cache()

        post_gpu = run_cmd([
            "nvidia-smi",
            f"--id={smi_id if smi_id is not None else idx}",
            "--query-gpu=temperature.gpu,power.draw,power.limit,clocks.current.sm,clocks.max.sm,pstate",
            "--format=csv,noheader",
        ])
        if post_gpu:
            emit(f"Post-run (temp, pwr, limit, sm_clk, max_clk, pstate): {post_gpu}")
        benchmarked += 1

    emit(f"\nBenchmarked: {benchmarked} GPU(s), Skipped: {skipped} GPU(s)")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nReport written to: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
