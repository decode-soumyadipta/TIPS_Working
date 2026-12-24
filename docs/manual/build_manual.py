# -*- coding: utf-8 -*-
"""Builds TIPS_User_Manual.pdf (and manual.html) from content.py and img/*.png.

    python build_manual.py            # needs Microsoft Edge (or Chrome) and pypdf

Pass 1 renders the PDF to find which page every heading lands on; pass 2 writes
those page numbers into the contents and adds PDF bookmarks. The screenshots are
produced from the running plugin by capture_screenshots.py.
"""
import html
import os
import re
import subprocess
import sys

from content import *  # noqa: F401,F403

HERE = os.path.dirname(os.path.abspath(__file__))
IMG = os.path.join(HERE, "img")
LOGO = os.path.join(os.path.dirname(os.path.dirname(HERE)), "assets", "tips_logo.png")
OUT_HTML = os.path.join(HERE, "manual.html")
OUT_PDF = os.path.join(HERE, "TIPS_User_Manual.pdf")

BROWSERS = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe"]


def e(text):
    """Escape, then apply the tiny inline markup."""
    t = html.escape(str(text), quote=False)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"(?<![\w*])\*(.+?)\*(?![\w*])", r"<i>\1</i>", t)
    t = re.sub(r"`(.+?)`", r"<code>\1</code>", t)
    return t


def mk(key):
    return '<span class="mk">@@{}@@</span>'.format(key)


def table(rows, head=("Setting", "What it does")):
    out = ['<table class="opts"><thead><tr><th>{}</th><th>{}</th></tr></thead><tbody>'.format(e(head[0]), e(head[1]))]
    for name, meaning in rows:
        out.append("<tr><td>{}</td><td>{}</td></tr>".format(e(name), e(meaning)))
    out.append("</tbody></table>")
    return "".join(out)


def table3(rows, head):
    out = ['<table class="opts three"><thead><tr>' + "".join("<th>{}</th>".format(e(h)) for h in head) + "</tr></thead><tbody>"]
    for r in rows:
        out.append("<tr>" + "".join("<td>{}</td>".format(e(c)) for c in r) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def figure(name, caption, cls=""):
    path = os.path.join(IMG, name + ".png")
    if not os.path.exists(path):
        return ""
    return '<figure class="{}"><img src="img/{}.png" alt="{}"><figcaption>{}</figcaption></figure>'.format(
        cls, name, e(caption), e(caption))


def steps(items):
    return "<ol class='steps'>" + "".join("<li>{}</li>".format(e(s)) for s in items) + "</ol>"


def bullets(items):
    return "<ul>" + "".join("<li>{}</li>".format(e(s)) for s in items) + "</ul>"


# ───────────────────────────────────────────────────────────────────────────

def build_body():
    toc = []          # (level, number, title, key)
    parts = []

    def chapter(num, title, key, flow=False):
        toc.append((1, num, title, key))
        parts.append('<h1 id="{k}" class="{c}"><span class="num">{n}</span>{t}</h1>{m}'.format(
            k=key, c="flow" if flow else "", n=num, t=e(title), m=mk(key)))

    def section(num, title, key):
        toc.append((2, num, title, key))
        parts.append('<h2 id="{k}"><span class="num">{n}</span>{t}</h2>{m}'.format(k=key, n=num, t=e(title), m=mk(key)))

    # 1 Requirements
    chapter("1", "System requirements", "c1")
    parts.append("<p>{}</p>".format(e(REQUIREMENTS_INTRO)))
    parts.append(table3(REQUIREMENTS, ("", "You need", "Notes")))
    section("1.1", "What uses the NVIDIA card", "c1-gpu")
    parts.append("<p>{}</p>".format(e(GPU_TABLE_INTRO)))
    parts.append(table3(GPU_TABLE, ("Tool", "Runs on", "Note")))
    section("1.2", "Windows tips", "c1-win")
    parts.append(bullets(WINDOWS_TIPS))

    # 2 Install
    chapter("2", "Installing and checking", "c2", flow=True)
    parts.append("<p>TIPS arrives as one folder named <b>TIPS</b> (about 6 GB). It already contains the plugin, the super-resolution model "
                 "and the GPU environment, so nothing is downloaded.</p>")
    section("2.1", "Install it", "c2-install")
    parts.append(steps(INSTALL_STEPS))
    section("2.2", "Check the graphics card", "c2-check")
    parts.append("<p>{}</p><pre>{}</pre><p>{}</p>".format(e(CHECK_GPU), html.escape(CHECK_GPU_CMD), e(CHECK_GPU_RESULT)))
    section("2.3", "Check that QGIS loads TIPS", "c2-startup")
    parts.append("<p>{}</p><pre>{}</pre><p>{}</p>".format(e(CHECK_STARTUP), html.escape(CHECK_STARTUP_CMD), e(CHECK_STARTUP_RESULT)))

    # 3 Panel
    chapter("3", "Finding your way around", "c3")
    parts.append("<p>{}</p>".format(e(PANEL_INTRO)))
    parts.append('<div class="pair">{}{}</div>'.format(
        figure("tab_inventory", "The Inventory tab", "side"), figure("home", "The Toolkit tab (tool list)", "side")))
    section("3.1", "The parts of the panel", "c3-parts")
    parts.append(table(PANEL_PARTS, ("Part", "What it does")))
    section("3.2", "Controls most tools share", "c3-shared")
    parts.append(table(SHARED, ("Control", "Meaning")))
    section("3.3", "Result names, units, large scenes, EO and thermal", "c3-names")
    parts.append("<p>{}</p><p>{}</p><p>{}</p><p>{}</p>".format(e(NAMING), e(LEGEND_NOTE), e(BIG_SCENES), e(EO_THERMAL)))

    # 4 Inventory
    chapter("4", "Inventory", "c4")
    parts.append("<p>{}</p>".format(e(INVENTORY_INTRO)))
    section("4.1", "Index your scenes (Insert data)", "c4-insert")
    parts.append('<div class="cols"><div class="body">{}</div>{}</div>'.format(
        steps(INSERT_STEPS), figure("insert_data", "The Insert data dialog")))
    section("4.2", "Search and load", "c4-search")
    parts.append("<p>{}</p>".format(e(INVENTORY_NOTE)))
    parts.append(table(INVENTORY_PARAMS, ("Control", "What it does")))

    # 5.. Tool chapters
    n = 5
    for title, blurb, keys in CHAPTERS:
        ck = "c{}".format(n)
        chapter(str(n), title, ck)
        parts.append("<p class='lead'>{}</p>".format(e(blurb)))
        for i, key in enumerate(keys, 1):
            t = TOOLS[key]
            num = "{}.{}".format(n, i)
            toc.append((2, num, t["title"], "t-" + key))
            body = ['<p class="where">TIPS panel &rsaquo; Toolkit &rsaquo; {} &rsaquo; <b>{}</b></p>'.format(e(title), e(t["title"])),
                    "<p>{}</p>".format(e(t["what"])),
                    table(t["opts"]),
                    '<p class="result"><b>You get:</b> {}</p>'.format(e(t["result"]))]
            if t.get("tip"):
                body.append('<p class="tip"><b>Note.</b> {}</p>'.format(e(t["tip"])))
            parts.append('<section class="tool" id="t-{k}"><h2><span class="num">{n}</span>{t}</h2>{m}<div class="cols">{fig}<div class="body">{b}</div></div></section>'.format(
                k=key, n=num, t=e(t["title"]), m=mk("t-" + key),
                fig=figure(key, t["title"] + " page"), b="".join(body)))
        n += 1

    # Recipes
    chapter(str(n), "Three typical jobs", "c{}".format(n))
    for j, (title, goal, st) in enumerate(RECIPES, 1):
        parts.append('<section class="recipe"><h2><span class="num">{}.{}</span>{}</h2>{}<p class="lead">{}</p>{}</section>'.format(
            n, j, e(title), mk("r{}".format(j)), e(goal), steps(st)))
        toc.append((2, "{}.{}".format(n, j), title, "r{}".format(j)))
    n += 1

    chapter(str(n), "When something does not work", "c{}".format(n), flow=True)
    parts.append(table(TROUBLE, ("Problem", "What to do")))
    n += 1
    chapter(str(n), "Glossary", "c{}".format(n), flow=True)
    parts.append(table(GLOSSARY, ("Term", "Meaning")))
    return "\n".join(parts), toc


CSS = """
@page { size: A4; margin: 16mm 14mm 16mm 14mm;
  @bottom-center { content: counter(page); font: 8.5pt 'Segoe UI', Arial, sans-serif; color: #6b6780; }
  @bottom-left { content: "TIPS User Manual"; font: 8pt 'Segoe UI', Arial, sans-serif; color: #9a97ab; } }
@page :first { margin: 0; @bottom-center { content: none; } @bottom-left { content: none; } }
:root { --accent:#4b3a7a; --accent2:#7b66b8; --ink:#1f1d2b; --mute:#6b6780; --line:#dcd8e8; --soft:#f4f2fa; }
* { box-sizing: border-box; }
html { font-family: 'Segoe UI', Arial, sans-serif; color: var(--ink); font-size: 9.6pt; line-height: 1.5; }
body { margin: 0; }
.mk { color:#fff; font-size:1px; line-height:0; position:absolute; }
.cover { height: 297mm; padding: 34mm 22mm; background: linear-gradient(160deg,#1b1530 0%,#3a2c63 60%,#5a47a0 100%); color:#fff; page-break-after: always; position:relative; }
.cover img { height: 22mm; margin-bottom: 18mm; }
.cover h1 { font-size: 34pt; line-height:1.1; margin: 0 0 4mm; padding:0; border:0; color:#fff; letter-spacing:-0.5px; page-break-before: auto; break-before: auto; }
.cover .sub { font-size: 15pt; font-weight:300; opacity:.92; margin-bottom: 14mm; }
.cover .chips span { display:inline-block; border:1px solid rgba(255,255,255,.45); border-radius: 12px; padding: 2px 10px; margin: 0 6px 6px 0; font-size: 9pt; }
.cover .foot { position:absolute; left:22mm; bottom:22mm; font-size:9.5pt; opacity:.8; }
h1 { font-size: 20pt; color: var(--accent); margin: 0 0 4mm; padding-bottom: 2mm; border-bottom: 2px solid var(--accent2); page-break-before: always; break-after: avoid; }
h1.flow { page-break-before: auto; margin-top: 9mm; }
h2 { font-size: 12.5pt; color: var(--accent); margin: 6mm 0 2mm; break-after: avoid; }
.num { display:inline-block; min-width: 11mm; color: var(--accent2); font-weight: 600; }
p { margin: 0 0 2.6mm; orphans: 3; widows: 3; }
p.lead { color: var(--mute); font-size: 10.2pt; }
p.where { color: var(--mute); font-size: 8.4pt; margin-bottom: 2mm; }
p.result { background: var(--soft); border-left: 3px solid var(--accent2); padding: 2mm 3mm; margin-top: 3mm; }
p.tip { border-left: 3px solid #d9a13b; background:#fff8e8; padding: 2mm 3mm; }
code, pre { font-family: Consolas, 'Cascadia Mono', monospace; font-size: 8.6pt; }
code { background:#efecf8; padding: 0 3px; border-radius: 3px; }
pre { background:#201c33; color:#e9e6f7; padding: 3mm; border-radius: 4px; white-space: pre-wrap; word-break: break-all; }
ul, ol { margin: 0 0 3mm 0; padding-left: 5mm; } li { margin-bottom: 1.4mm; }
ol.steps { counter-reset: s; list-style: none; padding-left: 0; }
ol.steps li { counter-increment: s; position: relative; padding-left: 8mm; }
ol.steps li::before { content: counter(s); position:absolute; left:0; top:0; width:5.5mm; height:5.5mm; border-radius:50%; background: var(--accent2); color:#fff; font-size:8pt; font-weight:600; text-align:center; line-height:5.5mm; }
table { border-collapse: collapse; width: 100%; margin: 1mm 0 3mm; font-size: 8.8pt; }
th { text-align:left; background: var(--accent); color:#fff; font-weight:600; padding: 1.4mm 2.4mm; }
td { padding: 1.5mm 2.4mm; border-bottom: 1px solid var(--line); vertical-align: top; }
tr:nth-child(even) td { background: #fbfaff; }
tr { break-inside: avoid; }
table.opts td:first-child { width: 33%; font-weight: 600; color: #2f2750; }
table.three td:first-child { width: 20%; font-weight:600; }
.cols { display: grid; grid-template-columns: 66mm 1fr; gap: 6mm; align-items: start; }
.cols > .body { min-width:0; }
section.tool { break-inside: avoid-page; margin-bottom: 6mm; }
figure { margin: 0; } figure img { width: 66mm; border: 1px solid var(--line); border-radius: 4px; display:block; }
figcaption { font-size: 7.8pt; color: var(--mute); margin-top: 1mm; }
.pair { display:flex; gap: 8mm; justify-content: center; margin: 2mm 0 4mm; } figure.side img { width: 70mm; }
.toc { page-break-after: always; }
.toc h1 { page-break-before: auto; }
.toc a { color: inherit; text-decoration: none; display:flex; }
.toc .l1 { font-weight:600; margin-top: 2.2mm; color: var(--accent); }
.toc .l2 { padding-left: 11mm; font-size: 9pt; }
.toc .dots { flex:1; border-bottom: 1px dotted #b9b4cf; margin: 0 2mm 3px; }
.toc .tn { color: var(--accent2); display:inline-block; min-width: 9mm; }
.howto { background: var(--soft); border-radius: 6px; padding: 3mm 5mm; margin: 4mm 0; }
"""


def render_html(body, toc, pages=None):
    pages = pages or {}
    toc_rows = []
    for lvl, num, title, key in toc:
        toc_rows.append('<a class="l{l}" href="#{k}"><span><span class="tn">{n}</span>{t}</span><span class="dots"></span><span>{p}</span></a>'.format(
            l=lvl, k=key, n=num, t=e(title), p=pages.get(key, "")))
    logo = '<img src="file:///{}" alt="TIPS">'.format(LOGO.replace("\\", "/")) if os.path.exists(LOGO) else ""
    cover = ('<div class="cover">{logo}<h1>Thermal Image Processing Suite</h1><div class="sub">User Manual</div>'
             '<div class="chips"><span>Version {v}</span><span>Windows 10 / 11</span><span>NVIDIA CUDA</span><span>QGIS 3.16+</span></div>'
             '<p style="margin-top:14mm;max-width:120mm;font-size:11pt;opacity:.9">{intro}</p>'
             '<div class="foot">{d}</div></div>').format(logo=logo, v=VERSION, intro=e(INTRO), d=DATE)
    howto = '<div class="howto"><b>How to use this manual</b>{}</div>'.format(bullets(HOW_TO_READ))
    return ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>TIPS User Manual</title><style>{css}</style></head><body>'
            '{cover}<div class="toc"><h1>Contents</h1>{howto}{rows}</div>{body}</body></html>').format(
        css=CSS, cover=cover, howto=howto, rows="".join(toc_rows), body=body)


def print_pdf(html_path, pdf_path):
    exe = next((b for b in BROWSERS if os.path.exists(b)), None)
    if not exe:
        sys.exit("Edge or Chrome is required to print the PDF.")
    url = "file:///" + html_path.replace("\\", "/")
    subprocess.run([exe, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", "--print-to-pdf=" + pdf_path, url],
                   check=True, timeout=300, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def locate_pages(pdf_path, keys):
    from pypdf import PdfReader
    reader = PdfReader(pdf_path)
    pages = {}
    for i, page in enumerate(reader.pages, 1):
        text = page.extract_text() or ""
        for k in re.findall(r"@@([\w-]+)@@", text):
            pages.setdefault(k, i)
    return pages, len(reader.pages)


def add_bookmarks(pdf_path, toc, pages):
    from pypdf import PdfReader, PdfWriter
    r = PdfReader(pdf_path)
    w = PdfWriter()
    w.append(r)
    parent = None
    for lvl, num, title, key in toc:
        p = pages.get(key)
        if not p:
            continue
        item = w.add_outline_item("{}  {}".format(num, title), p - 1, parent=parent if lvl == 2 else None)
        if lvl == 1:
            parent = item
    w.add_metadata({"/Title": "TIPS - Thermal Image Processing Suite - User Manual", "/Subject": "Version " + VERSION})
    tmp = pdf_path + ".tmp"
    with open(tmp, "wb") as fh:
        w.write(fh)
    os.replace(tmp, pdf_path)


def main():
    body, toc = build_body()
    with open(OUT_HTML, "w", encoding="utf-8") as fh:
        fh.write(render_html(body, toc))
    print_pdf(OUT_HTML, OUT_PDF)
    pages, total = locate_pages(OUT_PDF, [t[3] for t in toc])
    missing = [t[3] for t in toc if t[3] not in pages]
    with open(OUT_HTML, "w", encoding="utf-8") as fh:
        fh.write(render_html(body, toc, pages))
    print_pdf(OUT_HTML, OUT_PDF)
    pages2, total = locate_pages(OUT_PDF, [t[3] for t in toc])
    if pages2 != pages:                      # numbers shifted the layout: one more pass settles it
        with open(OUT_HTML, "w", encoding="utf-8") as fh:
            fh.write(render_html(body, toc, pages2))
        print_pdf(OUT_HTML, OUT_PDF)
        pages2, total = locate_pages(OUT_PDF, [t[3] for t in toc])
    add_bookmarks(OUT_PDF, toc, pages2)
    print("pages:", total, "| headings located:", len(pages2), "of", len(toc), "| missing:", missing)


if __name__ == "__main__":
    main()
