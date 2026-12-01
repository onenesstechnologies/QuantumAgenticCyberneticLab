"""Assembles static/index.html from parts. Run once."""
import os
OUT = 'D:/QuantumAgenticCyberneticLab/static/index.html'
parts = []
base = 'D:/QuantumAgenticCyberneticLab/html_parts/'
for i in ['1','2','3','4','5','6','7','8']:
    p = base + f'p{i}.html'
    if os.path.exists(p):
        parts.append(open(p,encoding='utf-8').read())
        print(f'  p{i}: {len(open(p,encoding="utf-8").read())} chars')
html = '\n'.join(parts)
with open(OUT,'w',encoding='utf-8') as f:
    f.write(html)
print(f'Total: {len(html)} chars written to {OUT}')
