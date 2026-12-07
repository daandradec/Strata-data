# Qwen4-35B-A3B vs Qwen3.8-Flash-Next IQ3_XXS on this PC

Measured 2026-12-06 on an RTX 5070 Ti 16 GB (PCIe 4.0 x16, the board's limit), 64 GB RAM, Ryzen 9 3900X, Windows 11,
Strata v0.2.28 (engine 0.1.73 for Qwen3.8, q4-lite 0.1.75.1 for Qwen4), every model at 131072 tokens of context on
127.0.0.1:38181, one request at a time. WSL and Docker Desktop were stopped (45 GiB of RAM available).
Raw logs and reports: `bench/run2/`.

## Speed (`terminal/tools/strata_bench.py --long --runs 3`, median)

| | Qwen3.8 IQ3_XXS | Qwen4 Balanced | Qwen4 Compact |
|---|---|---|---|
| Chat decode (tok/s) | 62.0 | 14.6 | **161.7** |
| Chat first token (s) | 0.63 | 0.51 | **0.13** |
| 4K prompt (tok/s) | 2,291 | 155 | **3,851** |
| 16K prompt (tok/s) | 3,657 | 175 | **3,752** |
| 32K prompt, first token (s) | 8.75 | 175.9 | **8.73** |
| Agent turn decode (tok/s) | 63.9 | 14.2 | **161.7** |

## Correctness (`tools/local_compare.py`, thinking on, 11 automatically graded tasks + ~111K-token needle)

| | Qwen3.8 IQ3_XXS | Qwen4 Balanced | Qwen4 Compact |
|---|---|---|---|
| Tasks passed | **11/11** | **11/11** | 9/11 |
| 111K-token needle | pass, 32 s | pass, 602 s | pass, 34 s |

Compact's two failures are real: in `merge_intervals` and `topo_sort` it wrote `list[list[int])` (a dropped bracket),
so the code does not compile. Its `probability` answer was right (`\frac{2}{9}`); the grader first missed the LaTeX
form and it is counted as a pass here. Eleven tasks are a small sample; the model card's agreement with the full
model is 96.8% (Balanced) and 89.3% (Compact).

## Why Balanced is slow here

Balanced (22.6 GB) does not fit 16 GB: the engine keeps 5,097 of 10,240 experts (10.2 GiB) on the card and 5,143
(8.0 GiB) in pinned RAM, and halves its prefill chunk to 256 tokens. Every prompt chunk then waits on the PCIe 4.0
link. The 12 GB RTX 5070 in the v0.2.28 release notes measured 29 tok/s decode and 416 tok/s at 16K on Balanced;
this board's PCIe 4.0 (the card supports 5.0) is the likely difference.

## RAM matters for Qwen3.8

With WSL/Docker holding about 32 GB, Qwen3.8 kept only 8.67 GiB of its experts in RAM and read the rest from the SSD:
10.1 tok/s decode and 1,066 tok/s at 16K, against 62.0 and 3,657 with the RAM free. Balanced's PLE Q8 table also
failed to lock in RAM then (Windows error 1455).
