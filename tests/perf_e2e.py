"""r63 A/B 性能轮：端到端批处理计时（real corpus）。
    env RCS_RECBATCH=4|6 控制 rec batch（None 则读默认）
"""
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from redact import pipeline
from redact.config import RedactConfig

os.environ["RCS_RECBATCH"] = os.environ.get("RCS_RECBATCH", "4")
DOCS = os.environ.get("ACALA_BENCH_DOCS", "")
if not DOCS:
    print("需设 ACALA_BENCH_DOCS=<案卷目录>")
    sys.exit(2)
if not DOCS:
    print("需设 ACALA_BENCH_DOCS=<案卷目录>")
    sys.exit(2)

def main():
    for _ in range(2):
        t0 = time.perf_counter()
        pipeline.run(inputs=[DOCS], cfg=RedactConfig())
        dt = time.perf_counter() - t0
        print(f"e2e {dt:.1f}s")

if __name__ == "__main__":
    main()
