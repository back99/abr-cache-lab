# Results summary

## Checks
- edge/viewer count match: 145/145 runs
- C7 LRU replay within 3 points: 145/145 runs (max diff 0.0087)
- failed runs: 0

## Findings
- H1 (BHR falls from d=3 to d=7): diff -0.1337 [-0.1529, -0.1145] -> supported
- H2 BHR part, changing, s=4: diff +0.0032 [-0.0009, +0.0072] -> holds (inside +-5 points)
- H2 BHR part, changing, s=6: diff +0.0039 [-0.0066, +0.0143] -> holds (inside +-5 points)
- H2 BHR part, changing, s=10: diff -0.0004 [-0.0156, +0.0148] -> holds (inside +-5 points)
- RQ3 best s at d=5, changing: [2, 4, 6]  s=2: BHR 0.203, p95 3.22s, s=4: BHR 0.206, p95 6.39s, s=6: BHR 0.207, p95 9.55s, s=10: BHR 0.202, p95 15.94s
- H2 BHR part, drop, s=4: diff +0.0045 [-0.0003, +0.0093] -> holds (inside +-5 points)
- H2 BHR part, drop, s=6: diff +0.0064 [-0.0005, +0.0133] -> holds (inside +-5 points)
- H2 BHR part, drop, s=10: diff +0.0054 [-0.0061, +0.0168] -> holds (inside +-5 points)
- RQ3 best s at d=5, drop: [2, 4, 6]  s=2: BHR 0.251, p95 3.09s, s=4: BHR 0.256, p95 6.22s, s=6: BHR 0.258, p95 9.39s, s=10: BHR 0.257, p95 15.42s
- H2 BHR part, stable, s=4: diff +0.0033 [-0.0031, +0.0098] -> holds (inside +-5 points)
- H2 BHR part, stable, s=6: diff +0.0030 [-0.0005, +0.0065] -> holds (inside +-5 points)
- H2 BHR part, stable, s=10: diff +0.0013 [-0.0036, +0.0063] -> holds (inside +-5 points)
- Section 6 check: drop under B / drop under A = 0.13 (< 0.5: make B the main RQ1 result)
