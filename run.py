#!/usr/bin/env python3
"""نقطة تشغيل الخادم: python run.py"""
import uvicorn
from orchestrator.config import settings

if __name__ == "__main__":
    uvicorn.run(
        "orchestrator.app:app",
        host=settings.host,
        port=settings.port,
        reload=False,
        log_level="info",
    )
