#!/usr/bin/env python3
"""تشغيل محلي للوحة المراقبة: python serve_local.py [-p 8080]"""
import os, sys, uvicorn

port = 8080
if "-p" in sys.argv:
    port = int(sys.argv[sys.argv.index("-p") + 1])
os.environ.setdefault("AUTO_CYCLE", "true")   # المجدول الساعي يعمل

uvicorn.run("orchestrator.app:app", host="0.0.0.0", port=port, log_level="info")
