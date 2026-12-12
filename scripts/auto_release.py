#!/usr/bin/env python3
"""Idempotent auto-release: tag+Release from VERSION + bilingual CHANGELOG.
Used by .github/workflows/release.yml (and runnable locally with gh CLI)."""
import os, re, subprocess, sys, pathlib
root = pathlib.Path(__file__).resolve().parent.parent
ver = (root/"VERSION").read_text().strip().lstrip("v")
tag = f"v{ver}"
repo = os.environ.get("GITHUB_REPOSITORY", "jimu2000/muse-task-coordinator")
def sec(name):
    t=(root/name).read_text(); m=re.search(rf'## v{re.escape(ver)}\n(.*?)(?=\n## v|\Z)',t,re.S)
    return m.group(1).strip() if m else ""
def gh(*a, check=True):
    return subprocess.run(["gh",*a],capture_output=True,text=True,check=check)
if gh("release","view",tag,"--repo",repo,check=False).returncode==0:
    print(f"NO_CHANGE {tag} release exists"); sys.exit(0)
notes=f"""# 🚀 {tag} · Muse Task Coordinator

## 🇨🇳 中文更新
{sec('CHANGELOG.md')}

## 🇬🇧 English
{sec('CHANGELOG.en.md')}

## 📚 安装教程 / Guides
- Cloudflare Worker: [中文](https://github.com/{repo}/blob/main/docs/WORKER.md) · [English](https://github.com/{repo}/blob/main/docs/WORKER.en.md)
- VPS: [中文](https://github.com/{repo}/blob/main/docs/VPS.md) · [English](https://github.com/{repo}/blob/main/docs/VPS.en.md)
"""
pathlib.Path("/tmp/auto-rel-notes.md").write_text(notes)
r=gh("release","create",tag,"--repo",repo,"--target","main","--title",f"{tag} · Muse Task Coordinator","--notes-file","/tmp/auto-rel-notes.md","--latest")
print(r.stdout.strip() or f"created {tag}")
