---
layout: post
title:  "Unlock RTX 4050 for +30% boost in hashcat"
lang: en
tags: [gpu_unlock, hashcat, runbook, Ubuntu]
category: tutorial
published: true
---

It is possible to unlock the tensor cores to their full speed in consumer series of NVIDIA GPUs using a kernel module. The original implementation is [https://github.com/Zagitta/gpu-unlock](https://github.com/Zagitta/gpu-unlock). My laptop's GPU is not yet fully supported by the unlock mod, but I tried it and the mod works. A little modification is needed before installing the mod.


### install

first check my gpu ID

```bash
lspci | grep -i nvidia
lspci -nnk -s 0000:32:00.0
```

it would say

```
32:00.0 VGA compatible controller [0300]: NVIDIA Corporation AD107M [GeForce RTX 4050 Max-Q / Mobile] [10de:28a1] (rev a1)
```

we need this `10de:28a1` ID.

then clone the repo:

```bash
git clone https://github.com/Zagitta/gpu-unlock
cd gpu-unlock
git checkout --detach 7eb51bccae0a0b7e599e084d971170e9a1e82d0c
```

`kernel/gpu_unlock/recipes.c` has a line
```
AD107(0x2882), AD107(0x28a0), AD107(0x28e0), AD107(0x28e1),
```

to which we need to add my GPU ID
```
AD107(0x2882), AD107(0x28a0), AD107(0x28a1), AD107(0x28e0), AD107(0x28e1),
```

like this:
```bash
sed -i 's/AD107(0x28a0),/AD107(0x28a0), AD107(0x28a1),/' kernel/gpu_unlock/recipes.c
```

then `make install`, `sudo nano /etc/default/grub` and add `gpu_unlock.targets=all` to GRUB_CMDLINE_LINUX_DEFAULT, `sudo update-grub`, `sudo shutdown -P now`.

if it loads successfully, the display would freeze on the first initialization (i had to input my LUKS password blindly) and then continues to load. can be verified with

```bash
sudo journalctl -k -b --no-pager | grep -i "gpu_unlock: unlocked"
```

### reinstall

if we need to edit or add another GPU ID on the same machine, edit the `kernel/gpu_unlock/recipes.c` and then (on Ubuntu):

```bash
make deb
sudo apt install --reinstall ./build/deb/gpu-unlock-dkms_2.0.0_all.deb
sudo update-initramfs -u -k "$(uname -r)"
sudo shutdown -P now
```

### power management

dynamic power management can interfere with this mod. to disable the power management:

```bash
cat /proc/driver/nvidia/params | grep DynamicPowerManagement
#would say 2

grep -rn DynamicPowerManagement /etc/modprobe.d /lib/modprobe.d /usr/lib/modprobe.d 2>/dev/null
# must only be in one file

echo 'options nvidia NVreg_DynamicPowerManagement=0x00' | sudo tee /etc/modprobe.d/nvidia-power-management.conf
sudo update-initramfs -u -k "$(uname -r)"
sudo shutdown -r now

grep DynamicPowerManagement /proc/driver/nvidia/params
#must be 0
cat /sys/bus/pci/devices/0000:32:00.0/power_state
#should stay in D0
```

to roll back this change:

```bash
sudo rm /etc/modprobe.d/nvidia-power-management.conf
sudo update-initramfs -u -k "$(uname -r)"
sudo shutdown -r now
```

### results

the benchmark is [bench_gpu_unlock.py](/assets/scripts/bench_gpu_unlock.py){: download="" }

```bash
#need to redo this one
#docker run  --gpus='"device=0"' --init --rm dizcza/docker-hashcat hashcat -b

powerprofilesctl set performance
#or
powerprofilesctl set balanced

#monitor
nvidia-smi dmon -i 2 -s pc

#benchmark
docker run --rm --gpus '"device=2"' -v /tmp:/work -w /work \
  pytorch/pytorch:2.6.0-cuda12.4-cudnn9-runtime \
  python3 /work/bench_gpu_unlock.py --label before-after
```


```
| Test | Balanced Before (30 W) | Balanced After (30 W) | Balanced Gain | Perf Before (55 W) | Perf After (55 W) | Perf Gain |
|---|---:|---:|---:|---:|---:|---:|
| **BF16 GEMM 4096** | 22.04 | **33.34** | **+51.3%** | 22.03 | **34.65** | **+57.3%** |
| **BF16 GEMM 8192** | 22.71 | **34.74** | **+53.0%** | 22.43 | **34.52** | **+53.9%** |
| **FP16 GEMM 4096** | 21.45 | **32.20** | **+50.1%** | 21.45 | **30.80** | **+43.6%** |
| **FP16 GEMM 8192** | 22.11 | **33.58** | **+51.9%** | 21.94 | **33.42** | **+52.3%** |
| **TF32 GEMM 4096** | 7.69 | **15.37** | **+99.9%** | 10.25 | **15.22** | **+48.5%** |
| **TF32 GEMM 8192** | 7.23 | **9.70** | **+34.2%** | 9.94 | **14.56** | **+46.5%** |
| **BF16 Causal SDPA** | 15.54 | **21.03** | **+35.3%** | 20.22 | **28.91** | **+43.0%** |
| **FP32 control** | 3.85 | 3.86 | +0.3% | 5.34 | 5.42 | +1.5% |
| *Post-run (Temp / Pwr / SM)* | *58 °C / 30.0 W / 1560 MHz* | *55 °C / 30.0 W / 1320 MHz* | — | *66 °C / 54.4 W / 2220 MHz* | *60 °C / 55.0 W / 1815 MHz* | — |

```

before:
```

#balanced
Python:    3.11.11
PyTorch:   2.6.0+cu124
CUDA:      12.4
cuDNN:     90100
cuBLAS:    available (preferred=_BlasBackend.Cublas)
Warmup:    15   Iters: 60
Guards:    max_util=0%   min_free=3072 MiB   load_samples=2

--- nvidia-smi (pre-run) ---
index, driver_version, name, pci.bus_id, power.limit [W], power.draw [W], temperature.gpu, memory.used [MiB], memory.total [MiB], utilization.gpu [%]
0, 595.99.02, NVIDIA GeForce RTX 4050 Laptop GPU, 00000000:32:00.0, [N/A], 1.36 W, 44, 15 MiB, 6141 MiB, 0 %

--- GPU 0: NVIDIA GeForce RTX 4050 Laptop GPU (CC 8.9, 20 SMs, 5772 MiB) ---
Pre-check OK (util=0%, free=5759 MiB)
Test                                Median (ms)    Mean (ms)     TFLOPS
-----------------------------------------------------------------------
BF16 GEMM 4096 (FP32 accum)               6.235        6.315      22.04
BF16 GEMM 8192 (FP32 accum)              48.425       48.499      22.71
FP16 GEMM 4096 (FP32 accum)               6.408        6.407      21.45
FP16 GEMM 8192 (FP32 accum)              49.720       51.837      22.11
TF32 GEMM 4096                           17.864       17.891       7.69
TF32 GEMM 8192                          152.136      152.151       7.23
FP32 GEMM 4096 (control)                 35.740       35.666       3.85
BF16 Causal SDPA 4x32x2048x128            8.845        9.044      15.54
Post-run (temp, pwr, limit, sm_clk, max_clk, pstate): 58, 29.96 W, [N/A], 1560 MHz, 3105 MHz, P3

#performance
Python:    3.11.11
PyTorch:   2.6.0+cu124
CUDA:      12.4
cuDNN:     90100
cuBLAS:    available (preferred=_BlasBackend.Cublas)
Warmup:    15   Iters: 60
Guards:    max_util=0%   min_free=3072 MiB   load_samples=2

--- nvidia-smi (pre-run) ---
index, driver_version, name, pci.bus_id, power.limit [W], power.draw [W], temperature.gpu, memory.used [MiB], memory.total [MiB], utilization.gpu [%]
0, 595.99.02, NVIDIA GeForce RTX 4050 Laptop GPU, 00000000:32:00.0, [N/A], 1.58 W, 48, 15 MiB, 6141 MiB, 0 %

--- GPU 0: NVIDIA GeForce RTX 4050 Laptop GPU (CC 8.9, 20 SMs, 5772 MiB) ---
Pre-check OK (util=0%, free=5759 MiB)
Test                                Median (ms)    Mean (ms)     TFLOPS
-----------------------------------------------------------------------
BF16 GEMM 4096 (FP32 accum)               6.239        6.320      22.03
BF16 GEMM 8192 (FP32 accum)              49.013       48.859      22.43
FP16 GEMM 4096 (FP32 accum)               6.408        6.430      21.45
FP16 GEMM 8192 (FP32 accum)              50.125       50.073      21.94
TF32 GEMM 4096                           13.406       13.398      10.25
TF32 GEMM 8192                          110.670      110.686       9.94
FP32 GEMM 4096 (control)                 25.717       25.671       5.34
BF16 Causal SDPA 4x32x2048x128            6.799        6.799      20.22
Post-run (temp, pwr, limit, sm_clk, max_clk, pstate): 66, 54.35 W, [N/A], 2220 MHz, 3105 MHz, P0


```


after:
```
#balanced
Python:    3.11.11
PyTorch:   2.6.0+cu124
CUDA:      12.4
cuDNN:     90100
cuBLAS:    available (preferred=_BlasBackend.Cublas)
Warmup:    15   Iters: 60
Guards:    max_util=0%   min_free=3072 MiB   load_samples=2

--- nvidia-smi (pre-run) ---
index, driver_version, name, pci.bus_id, power.limit [W], power.draw [W], temperature.gpu, memory.used [MiB], memory.total [MiB], utilization.gpu [%]
0, 595.99.02, NVIDIA GeForce RTX 4050 Laptop GPU, 00000000:32:00.0, [N/A], 1.60 W, 45, 15 MiB, 6141 MiB, 0 %

--- GPU 0: NVIDIA GeForce RTX 4050 Laptop GPU (CC 8.9, 20 SMs, 5772 MiB) ---
Pre-check OK (util=0%, free=5759 MiB)
Test                                Median (ms)    Mean (ms)     TFLOPS
-----------------------------------------------------------------------
BF16 GEMM 4096 (FP32 accum)               4.122        4.044      33.34
BF16 GEMM 8192 (FP32 accum)              31.653       31.781      34.74
FP16 GEMM 4096 (FP32 accum)               4.268        4.295      32.20
FP16 GEMM 8192 (FP32 accum)              32.740       32.733      33.58
TF32 GEMM 4096                            8.942        8.926      15.37
TF32 GEMM 8192                          113.319      113.332       9.70
FP32 GEMM 4096 (control)                 35.626       35.688       3.86
BF16 Causal SDPA 4x32x2048x128            6.535        6.554      21.03
Post-run (temp, pwr, limit, sm_clk, max_clk, pstate): 55, 29.98 W, [N/A], 1320 MHz, 3105 MHz, P3

#performance
Python:    3.11.11
PyTorch:   2.6.0+cu124
CUDA:      12.4
cuDNN:     90100
cuBLAS:    available (preferred=_BlasBackend.Cublas)
Warmup:    15   Iters: 60
Guards:    max_util=0%   min_free=3072 MiB   load_samples=2

--- nvidia-smi (pre-run) ---
index, driver_version, name, pci.bus_id, power.limit [W], power.draw [W], temperature.gpu, memory.used [MiB], memory.total [MiB], utilization.gpu [%]
0, 595.99.02, NVIDIA GeForce RTX 4050 Laptop GPU, 00000000:32:00.0, [N/A], 1.65 W, 46, 15 MiB, 6141 MiB, 0 %

--- GPU 0: NVIDIA GeForce RTX 4050 Laptop GPU (CC 8.9, 20 SMs, 5772 MiB) ---
Pre-check OK (util=0%, free=5759 MiB)
Test                                Median (ms)    Mean (ms)     TFLOPS
-----------------------------------------------------------------------
BF16 GEMM 4096 (FP32 accum)               3.967        4.034      34.65
BF16 GEMM 8192 (FP32 accum)              31.851       31.874      34.52
FP16 GEMM 4096 (FP32 accum)               4.463        4.304      30.80
FP16 GEMM 8192 (FP32 accum)              32.898       32.821      33.42
TF32 GEMM 4096                            9.029        8.998      15.22
TF32 GEMM 8192                           75.516       74.797      14.56
FP32 GEMM 4096 (control)                 25.380       25.377       5.42
BF16 Causal SDPA 4x32x2048x128            4.754        4.758      28.91
Post-run (temp, pwr, limit, sm_clk, max_clk, pstate): 60, 54.97 W, [N/A], 1815 MHz, 3105 MHz, P0


```