#!/usr/bin/env python3
"""
تفعيل التشغيل الدائم 24/7 على GitHub Actions — بأمر واحد، دون أي عمل يدوي.

    python setup_cloud.py --repo https://github.com/USERNAME/tg-team.git

ما يفعله تلقائياً:
  1. ينشئ المستودع محلياً (git init) ويضيف كل الملفات (بلا .env — آمن)
  2. يدفع إلى GitHub
  3. يرفع التوكنات الستة **كأسرار مشفّرة** (Secrets) عبر GitHub API
  4. يرفع DEBATE_CHAT_ID ووقت التشغيل
  5. يشغّل الـworkflow فوراً

المتطلبات:
  • مستودع GitHub **عام** أنشأته أنت (فارغ) — لا يحتاج أي إعداد آخر
  • GitHub Personal Access Token بصلاحية `repo` + `workflow`
      https://github.com/settings/tokens/new?scopes=repo,workflow
      مرّره في البيئة:  GH_TOKEN=ghp_xxx python setup_cloud.py --repo ...
  • git مثبّت (متوفر افتراضياً على معظم الأنظمة)

بديل بلا GH_TOKEN: أنشئ الأسرار من الواجهة (يُطبع لك سكربت جاهز للصق).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx

from orchestrator.env_loader import load_env, mask

ROOT = Path(__file__).resolve().parent
API = "https://api.github.com"
WORKFLOW = "bot-24-7.yml"

SECRET_KEYS = [
    "MANAGER_TOKEN", "STRUCTURE_TOKEN", "LIQUIDITY_TOKEN",
    "TREND_TOKEN", "MOMENTUM_TOKEN", "VOLATILITY_TOKEN",
    "DEBATE_CHAT_ID", "GROQ_API_KEY", "OPENAI_API_KEY",
]


def sh(cmd: list[str], cwd: Path = ROOT, check: bool = True) -> subprocess.CompletedProcess:
    print(f"  $ {' '.join(cmd)}")
    return subprocess.run(cmd, cwd=cwd, check=check, text=True,
                          capture_output=True)


def parse_repo(url: str) -> tuple[str, str]:
    url = url.rstrip(".git").rstrip("/")
    if url.startswith("git@"):
        path = url.split(":", 1)[1]
    else:
        path = "/".join(url.split("/")[-2:])
    owner, _, name = path.partition("/")
    if not owner or not name:
        raise SystemExit("❌ صيغة المستودع غير صحيحة. مثال:\n"
                         "   https://github.com/username/tg-team.git")
    return owner, name


def encrypt_secret(public_key: str, secret_value: str) -> str:
    """تشفير سرّ GitHub (libsodium sealed box) — مطلوب لواجهة الأسرار."""
    from nacl import encoding, public
    pk = public.PublicKey(public_key.encode(), encoding.Base64Encoder())
    box = public.SealedBox(pk)
    return base64.b64encode(box.encrypt(secret_value.encode())).decode()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True,
                    help="رابط مستودع GitHub العام الفارغ")
    ap.add_argument("--branch", default="main")
    args = ap.parse_args()

    load_env()
    owner, name = parse_repo(args.repo)
    token = os.getenv("GH_TOKEN", "").strip()
    print("═" * 62)
    print("  تفعيل التشغيل الدائم 24/7 على GitHub Actions")
    print(f"  المستودع: {owner}/{name}")
    print("═" * 62)

    # ── 1) git: تهيئة + إضافة + إيداع ────────────────────────────────
    print("\n[1/5] تجهيز المستودع المحلي…")
    try:
        sh(["git", "init", "-q"], check=False)
        sh(["git", "add", "-A"])
        sh(["git", "-c", "user.name=tg-orchestrator",
            "-c", "user.email=bot@local", "commit", "-qm",
            "deploy: telegram bot team 24/7"], check=False)
        sh(["git", "branch", "-M", args.branch], check=False)
        remotes = sh(["git", "remote"], check=False).stdout.split()
        if "origin" in remotes:
            sh(["git", "remote", "set-url", "origin", args.repo])
        else:
            sh(["git", "remote", "add", "origin", args.repo])
    except subprocess.CalledProcessError as exc:
        print(f"❌ git: {exc.stderr[:300] if exc.stderr else exc}")
        return 1
    # تأكد أن .env غير متتبَّع
    tracked = sh(["git", "ls-files"], check=False).stdout
    if any(line.strip() == ".env" for line in tracked.splitlines()):
        print("❌ خطر: .env متتبَّع في git — أُوقفت العملية لحماية أسرارك.")
        return 1
    print("  ✅ .env غير متتبَّع")

    # ── 2) الدفع ─────────────────────────────────────────────────────
    print("\n[2/5] الدفع إلى GitHub…")
    url = args.repo
    if token and url.startswith("https://"):
        url = url.replace("https://", f"https://x-access-token:{token}@")
    push = subprocess.run(["git", "push", "-u", url, args.branch, "--force"],
                          cwd=ROOT, text=True, capture_output=True)
    if push.returncode != 0:
        err = (push.stderr or push.stdout)[:500]
        print(f"❌ فشل الدفع:\n{err}")
        print("\n💡 تحقق من: صحة الرابط، وصلاحية GH_TOKEN (repo + workflow)،")
        print("   وأن المستودع عام وأنشأته فارغاً (بلا README).")
        return 1
    print(f"  ✅ دُفع إلى {owner}/{name} @ {args.branch}")
    # نظّف الرابط من التوكن (حماية إضافية)
    sh(["git", "remote", "set-url", "origin", args.repo], check=False)

    # ── 3) الأسرار عبر API ───────────────────────────────────────────
    if not token:
        print("\n[3/5] GH_TOKEN غير موجود — سأطبع الأسرار لتضيفها من الواجهة:")
        for k in SECRET_KEYS:
            v = os.getenv(k, "")
            print(f"   {k} = {v or '(فارغ)'}")
        print("\n   Settings → Secrets and variables → Actions → New repository secret")
        print("[4/5] ثم: Actions → bot-24-7 → Run workflow")
        return 0

    print("\n[3/5] رفع الأسرار المشفّرة…")
    headers = {"Authorization": f"Bearer {token}",
               "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    with httpx.Client(timeout=30, headers=headers) as c:
        repo_info = c.get(f"{API}/repos/{owner}/{name}")
        if repo_info.status_code != 200:
            print(f"❌ تعذّر الوصول للمستودع: {repo_info.text[:200]}")
            return 1
        if repo_info.json().get("private"):
            print("⚠️ المستودع خاص: دقائق Actions محدودة (2000/شهر). "
                  "اجعله عاماً لدقائق غير محدودة.")
        pk_res = c.get(f"{API}/repos/{owner}/{name}/actions/secrets/public-key")
        if pk_res.status_code != 200:
            print(f"❌ تعذّر جلب مفتاح التشفير: {pk_res.text[:200]}")
            return 1
        pk = pk_res.json()

        ok = 0
        for key in SECRET_KEYS:
            value = os.getenv(key, "").strip()
            if not value:
                continue
            try:
                enc = encrypt_secret(pk["key"], value)
            except ImportError:
                print("❌ مكتبة PyNaCl مطلوبة: pip install pynacl")
                return 1
            r = c.put(f"{API}/repos/{owner}/{name}/actions/secrets/{key}",
                      json={"encrypted_value": enc, "key_id": pk["key_id"]})
            if r.status_code in (201, 204):
                ok += 1
                print(f"  ✅ {key} = {mask(value)}")
            else:
                print(f"  ❌ {key}: {r.status_code} {r.text[:120]}")
        print(f"  → {ok} سرّاً مرفوعاً")

        # ── 4) تشغيل الـworkflow ─────────────────────────────────────
        print("\n[4/5] تشغيل الـworkflow الآن…")
        runs = c.get(f"{API}/repos/{owner}/{name}/actions/workflows/{WORKFLOW}/runs",
                     params={"per_page": 1})
        latest = (runs.json().get("workflow_runs") or [None])[0] if runs.status_code == 200 else None
        if latest and latest.get("status") in ("in_progress", "queued"):
            print(f"  ✅ يعمل بالفعل: {latest['html_url']}")
        else:
            disp = c.post(f"{API}/repos/{owner}/{name}/actions/workflows/"
                          f"{WORKFLOW}/dispatches",
                          json={"ref": args.branch})
            if disp.status_code == 204:
                print("  ✅ أُطلق التشغيل")
            else:
                print(f"  ⚠️ تعذّر الإطلاق التلقائي ({disp.status_code}) — "
                      "شغّله من تبويب Actions")

    print("\n[5/5] تم!")
    print(f"  🔗 المتابعة: https://github.com/{owner}/{name}/actions")
    print("  📱 البوتات ستعمل الآن 24/7 — أرسل /idea في مجموعتك للاختبار")
    return 0


if __name__ == "__main__":
    sys.exit(main())
