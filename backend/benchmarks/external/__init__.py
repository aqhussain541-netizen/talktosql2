"""
External public-benchmark adapters (Spider, BIRD, WikiSQL) -- converts each
dataset's own format into this suite's internal entry shape so they can be
run through the exact same run_benchmark.py/report.py pipeline the synthetic
dataset uses. See benchmarks/README.md for what's real data vs. a labeled
synthetic sample, and why (network reachability differs per dataset).

Nothing under app/ is imported or modified by anything in this package.
"""
