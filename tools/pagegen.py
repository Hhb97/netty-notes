#!/usr/bin/env python3
"""笔记页生成器：统一 front matter / 摘要 / 章节 / SVG 图 / 深化 / 常见坑 / 自测题 的骨架。"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def fig(nodes, edges, caption, head='', foot='', vb=(0, 0, 760, 210)):
    """nodes: (x,y,w,h,label,sub,cls)；edges: (x1,y1,x2,y2,kind) kind in l/la"""
    out = ['<figure class="fig">',
           '<svg viewBox="%d %d %d %d" class="dg" role="img" aria-label="%s">' % (*vb, caption)]
    if head:
        out.append('<text class="ts" x="380" y="24" text-anchor="middle">%s</text>' % head)
    for x, y, w, h, label, sub, cls in nodes:
        out.append('<rect class="%s" x="%d" y="%d" width="%d" height="%d" rx="9"/>' % (cls, x, y, w, h))
    for x1, y1, x2, y2, kind in edges:
        out.append('<line class="%s" x1="%d" y1="%d" x2="%d" y2="%d" marker-end="url(#%s)"/>'
                   % (kind, x1, y1, x2, y2, 'arr' if kind == 'l' else 'arr-a'))
    for x, y, w, h, label, sub, cls in nodes:
        if sub:
            out.append('<text class="ts" x="%d" y="%d" text-anchor="middle" dominant-baseline="middle">%s</text>'
                       % (x + w // 2, y + h // 2 - 9, label))
            out.append('<text class="ts" x="%d" y="%d" text-anchor="middle" dominant-baseline="middle">%s</text>'
                       % (x + w // 2, y + h // 2 + 10, sub))
        else:
            out.append('<text class="ts" x="%d" y="%d" text-anchor="middle" dominant-baseline="middle">%s</text>'
                       % (x + w // 2, y + h // 2, label))
    if foot:
        out.append('<rect class="bg" x="20" y="%d" width="720" height="24" rx="7"/>' % (vb[3] - 32))
        out.append('<text class="ts" x="380" y="%d" text-anchor="middle" dominant-baseline="middle">%s</text>'
                   % (vb[3] - 20, foot))
    out.append('</svg>')
    out.append('<figcaption>%s</figcaption>' % caption)
    out.append('</figure>')
    return '\n'.join(out)


def write(path, level, tags, summary, h1, abstract, sections, figure, deepen, pitfalls, questions, example=None, advanced=None):
    """sections: list of (title, body_markdown)；figure: fig() 返回值，插在第一个 section 之后。"""
    parts = ['---', 'level: %s' % level, 'tags: [%s]' % ', '.join(tags), 'summary: %s' % summary, '---', '', '# ' + h1, '',
             '> [!ABSTRACT] 一句话版本']
    parts += ['> - ' + a for a in abstract]
    parts += ['', sections[0][0], '', sections[0][1].strip(), '', figure, '']
    for title, body in sections[1:]:
        parts += [title, '', body.strip(), '']
    if example:
        parts += ['## 例子：' + example[0], '', example[1].strip(), '']
    parts += ['## 深化：' + deepen[0], '']
    parts += ['- ' + b for b in deepen[1]]
    if len(deepen) > 2:
        parts += ['', '> [!TIP] ' + deepen[2][0], '> ' + deepen[2][1]]
    if advanced:
        parts += ['', '## 进阶：' + advanced[0], '', advanced[1].strip()]
    parts += ['', '## 常见坑', '']
    parts += ['%d. %s' % (i, p) for i, p in enumerate(pitfalls, 1)]
    parts += ['', '## 自测题', '']
    for q, a in questions:
        parts += ['> [!QUESTION] %s' % q, '> %s' % a, '']
    p = ROOT / 'docs' / (path + '.md')
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('\n'.join(parts).rstrip() + '\n', encoding='utf-8')
    return p
