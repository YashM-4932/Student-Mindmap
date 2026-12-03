import sys, re, html, markdown
src, out = sys.argv[1], sys.argv[2]
text = open(src, encoding="utf-8").read()
blocks = []
def keep(m):
    blocks.append(m.group(1)); return f"\n\nMERMAID{len(blocks)-1}\n\n"
text = re.sub(r"```mermaid\n(.*?)```", keep, text, flags=re.S)
body = markdown.markdown(text, extensions=["tables", "fenced_code"])
import os
base = os.path.dirname(os.path.abspath(src)).replace(chr(92), "/")
body = body.replace('src="assets/', f'src="file:///{base}/assets/')
for i, b in enumerate(blocks):
    body = body.replace(f"<p>MERMAID{i}</p>", f'<div class="diagram d{i}"><pre class="mermaid">{html.escape(b)}</pre></div>')
css = """
@page { size: A4; margin: 13mm 13mm 13mm 13mm; }
body { font-family: 'Segoe UI', Arial, sans-serif; font-size: 8.6pt; line-height: 1.32; color: #1b1f24; }
h1 { font-size: 15pt; margin: 0 0 3px; color: #3b2a7a; }
h2 { font-size: 11pt; margin: 10px 0 4px; color: #3b2a7a; border-bottom: 1.5px solid #d9d2f0; padding-bottom: 2px; break-after: avoid; }
p { margin: 3px 0 5px; }
ul { margin: 2px 0 5px; padding-left: 16px; } li { margin: 1px 0; }
table { border-collapse: collapse; width: 100%; margin: 4px 0 7px; font-size: 7.9pt; break-inside: auto; }
tr { break-inside: avoid; }
th { background: #efeaff; text-align: left; font-weight: 600; }
th, td { border: 1px solid #d6d6e0; padding: 2.5px 5px; vertical-align: top; }
code { font-family: Consolas, monospace; font-size: 7.6pt; background: #f4f2fa; padding: 0 2px; border-radius: 2px; }
pre { background: #f7f6fb; border: 1px solid #e2def0; padding: 5px 7px; font-size: 7.3pt; line-height: 1.3; white-space: pre-wrap; margin: 4px 0 6px; break-inside: avoid; }
pre code { background: none; padding: 0; }
.diagram { text-align: center; margin: 4px 0 8px; break-inside: avoid; }
.diagram pre.mermaid { background: none; border: none; padding: 0; }
.diagram svg { max-width: 100% !important; height: auto; }
.d0 svg { max-height: 230px; }
img { width: 100%; margin: 2px 0 0; }
p:has(> img) { margin: 4px 0 0; }
em { color: #4a4f57; }
"""
page = f"""<!doctype html><html><head><meta charset="utf-8"><title>Student Mindmap Architecture</title>
<style>{css}</style>
<script src="https://cdn.jsdelivr.net/npm/mermaid@10.9.1/dist/mermaid.min.js"></script></head>
<body>{body}
<script>mermaid.initialize({{startOnLoad:false, theme:'neutral', flowchart:{{htmlLabels:true, curve:'basis', nodeSpacing:22, rankSpacing:28}}, er:{{fontSize:11}}, themeVariables:{{fontSize:'12px'}}}});
mermaid.run().then(()=>{{document.title='READY';}});</script></body></html>"""
open(out, "w", encoding="utf-8").write(page)
