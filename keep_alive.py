#!/usr/bin/env python3
"""
مُبقٍ (keep-alive pinger) — يمنع نوم التطبيق على المنصات المجانية.

    python keep_alive.py --url https://my-app.onrender.com/health --interval 600

لماذا: Render Free ينام بعد 15 دقيقة بلا زيارات، وبوت الاستقصاء يحتاج عملية مستمرة.
هذا السكربت يضرب /health كل 10 دقائق → يبقى التطبيق مستيقظاً 24/7.
"""
from __future__ import annotations

import argparse
import time
import httpx


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True, help="رابط /health للتطبيق")
    ap.add_argument("--interval", type=int, default=600,
                    help="الفاصل بالثواني (افتراضي 600 = 10 دقائق)")
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()

    print(f"💓 مُبقٍ يعمل على {args.url} كل {args.interval}ث — Ctrl+C للإيقاف")
    ok = fail = 0
    while True:
        t0 = time.time()
        try:
            r = httpx.get(args.url, timeout=45)
            ok += 1
            print(f"✅ {r.status_code} في {time.time()-t0:.1f}ث "
                  f"(نجاح {ok} · فشل {fail})")
        except Exception as exc:  # noqa: BLE001
            fail += 1
            print(f"⚠️ فشل: {type(exc).__name__} (نجاح {ok} · فشل {fail})")
        if args.once:
            return 0 if not fail else 1
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
