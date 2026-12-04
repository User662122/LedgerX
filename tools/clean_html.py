"""Generate the desktop version of ledgerlive.html from the Drive original.

The Drive original was saved from a Cloudflare-protected page. Three
Cloudflare artefacts break it outside that page:

1. ``<script type="ab8f...-text/javascript">`` — browsers ignore unknown
   script types, so the whole app would never run.
2. ``if (!window.__cfRLUnblockHandlers) return false;`` guards on every
   inline handler — ``__cfRLUnblockHandlers`` only exists under
   Cloudflare, so every click would silently do nothing.
3. The rocket-loader ``<script>`` tag — only needed by Cloudflare.

This script removes those three artefacts and the unwanted month-cards slide.
The remaining dashboard retains the original design. 

Usage: python tools/clean_html.py
Reads:  google_drive/ledgerlive.html
Writes: build/ledgerlive-cleaned.html (does not replace the customised desktop UI)
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "google_drive" / "ledgerlive.html"
DST = ROOT / "build" / "ledgerlive-cleaned.html"


def clean(html: str) -> str:
    # 1. Normalise the obfuscated script type so the browser runs it.
    html = re.sub(
        r'<script type="[a-f0-9]+-text/javascript">',
        "<script>",
        html,
    )
    # 2. Drop every Cloudflare handler guard.
    html = html.replace("if (!window.__cfRLUnblockHandlers) return false; ", "")
    html = html.replace("if (!window.__cfRLUnblockHandlers) return false;", "")
    # 3. Drop the rocket-loader tag.
    html = re.sub(
        r'<script src="/cdn-cgi/scripts/[^"]*rocket-loader[^"]*"[^>]*></script>',
        "",
        html,
    )
    # The user does not need the separate month-cards slide.
    html, count = re.subn(
        r'<section class="slide" style="padding:0;background:#eaf1f8">\s*'
        r'<iframe title="Live Month Cards.*?</section>',
        '', html, count=1, flags=re.S,
    )
    if count != 1:
        raise ValueError("Expected month-cards slide not found")
    # A failed read must never be presented as an audited zero balance.
    html = html.replace("if (!res.ok || ct.indexOf('application/json') === -1) throw new Error('no JSON API at /api/data');", "if (!res.ok) { var err = await res.json(); throw new Error(err.error || 'Database read failed'); }\n    if (ct.indexOf('application/json') === -1) throw new Error('Invalid API response');")
    start = html.index("  } catch (e) {\n    if (tbl) tbl.innerHTML", html.index('async function bootLiveData'))
    end = html.index('\n  }\n}', start)
    html = html[:start] + """  } catch (e) {
    tbRawData = [];
    setText('tb-badge', 'DATA UNAVAILABLE');
    setText('tb-varbadge', 'DATA UNAVAILABLE');
    setText('tb-badge-line', 'DATA UNAVAILABLE');
    refreshAliasUI();
    if (tbl) { tbl.innerHTML = ''; var row = tbl.insertRow(); var cell = row.insertCell(); cell.colSpan = 8; cell.style.padding = '28px'; cell.style.color = '#b91c1c'; cell.textContent = 'Could not read database: ' + e.message; }
    return;
  } finally {
    refreshAliasUI();
  }
  renderTBTable();""" + html[end+4:]
    return html


def main() -> int:
    if not SRC.exists():
        print(f"Missing source file: {SRC}", file=sys.stderr)
        return 1
    original = SRC.read_text(encoding="utf-8")
    cleaned = clean(original)
    DST.parent.mkdir(parents=True, exist_ok=True)
    DST.write_text(cleaned, encoding="utf-8")
    print(f"Wrote {DST} ({len(cleaned)} chars)")
    # Sanity checks: none of the Cloudflare artefacts may survive.
    for needle in ("__cfRLUnblockHandlers", "rocket-loader"):
        if needle in cleaned:
            print(f"WARNING: '{needle}' still present in output", file=sys.stderr)
    if '<script type="ab8f' in cleaned:
        print("WARNING: obfuscated script type still present", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
