#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""索引标注：为手册 PDF 的章节标题加黄色高亮，另存新文件，原稿与既有批注不动。

用法
----
1) 导出标题候选（建 entries.json 用）：
   python index_mark.py book.pdf --scan
2) 校验页码（不写文件）：
   python index_mark.py book.pdf --entries entries.json --dry-run
3) 正式标注：
   python index_mark.py book.pdf --entries entries.json -o book_索引标注.pdf

entries.json 结构见 assets/entries.example.json。
"""
import argparse
import json
import re
import sys
from collections import Counter

try:
    import pymupdf
except ImportError:  # 兼容旧包名
    import fitz as pymupdf

IDX_TITLE = '索引标注'
DEFAULT_COLOR = 'FFFF00'      # PDF 高亮调色板「黄色」
DEFAULT_MIN_SIZE = 10.2       # 标题字号下限；页眉与页码同号，故不能只靠字号筛


def norm(s):
    """去空白与全角空格，用于标题比对（「3.1  主要部件」双空格也能命中）。"""
    return re.sub(r'\s+', '', s).replace('\u3000', '')


def hex_to_rgb(h):
    h = h.lstrip('#')
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


def build_index(doc, min_size):
    """{PDF页: {归一化标题: line}}，一次扫描供全部查表。

    同一页出现同文多行时（出血区重复文字、目录页等），优先取落在裁切区内的那一行。
    """
    idx = {}
    for i, pg in enumerate(doc):
        W, H = pg.rect.width, pg.rect.height
        safe = pymupdf.Rect(W * 0.04, H * 0.04, W * 0.96, H * 0.96)
        cand = {}
        for b in pg.get_text('dict')['blocks']:
            for l in b.get('lines', []):
                if not l['spans'] or max(s['size'] for s in l['spans']) < min_size:
                    continue
                txt = ''.join(s['text'] for s in l['spans']).strip()
                if not txt:
                    continue
                k = norm(txt)
                score = (safe.contains(pymupdf.Rect(l['bbox'])),
                         pymupdf.Rect(l['bbox']).width)
                if k not in cand or score > cand[k][0]:
                    cand[k] = (score, l)
        idx[i + 1] = {k: v[1] for k, v in cand.items()}
    return idx


def detect_offset(doc, idx, entries):
    """优先按条目命中率反推偏移；无数字页码条目时退回页脚数字投票。"""
    numeric = [e for e in entries if e.get('page') and str(e['page']).isdigit()]
    if numeric:
        best, best_n = 0, -1
        for off in range(-10, 13):
            n = sum(1 for e in numeric
                    if norm(e['text']) in idx.get(int(e['page']) + off, {}))
            if n > best_n:
                best, best_n = off, n
        return best, '%d/%d 条目命中' % (best_n, len(numeric))
    votes = Counter()
    for i, pg in enumerate(doc):
        h = pg.rect.height
        for b in pg.get_text('dict')['blocks']:
            for l in b.get('lines', []):
                if not l['spans']:
                    continue
                txt = ''.join(s['text'] for s in l['spans']).strip()
                if txt.isdigit() and len(txt) <= 3 and l['bbox'][1] > h * 0.85:
                    votes[i + 1 - int(txt)] += 1
    return (votes.most_common(1)[0][0] if votes else 0), '页脚数字投票'


def line_rect(l):
    r = pymupdf.Rect(l['bbox'])
    for s in l['spans']:
        r |= pymupdf.Rect(s['bbox'])
    r.x0 -= 0.6
    r.x1 += 0.6
    return r


def annot_sig(doc):
    """既有批注指纹：类型 + 坐标 + 内容，用于校验未被改动。"""
    sig = []
    for i, pg in enumerate(doc):
        for a in (pg.annots() or []):
            if a.type[1] == 'Highlight' and a.info.get('title') == IDX_TITLE:
                continue
            sig.append((i + 1, a.type[1], tuple(round(v, 2) for v in a.rect),
                        a.info.get('content', '')[:40]))
    return sig


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('pdf')
    ap.add_argument('--entries', help='条目 JSON 文件')
    ap.add_argument('-o', '--out', help='输出 PDF（缺省 = 源文件名_索引标注.pdf）')
    ap.add_argument('--offset', default='auto', help='印刷页码偏移；auto 为自动识别')
    ap.add_argument('--color', default=DEFAULT_COLOR, help='高亮颜色 RRGGBB，默认 FFFF00')
    ap.add_argument('--min-size', type=float, default=DEFAULT_MIN_SIZE)
    ap.add_argument('--scan', action='store_true', help='导出标题候选清单')
    ap.add_argument('--dry-run', action='store_true', help='只校验页码，不写文件')
    a = ap.parse_args()

    doc = pymupdf.open(a.pdf)
    idx = build_index(doc, a.min_size)

    if a.scan:
        for i, pg in enumerate(doc):
            for txt, l in [(t, l) for t, l in
                           (((''.join(s['text'] for s in l['spans']).strip(), l))
                            for b in pg.get_text('dict')['blocks'] for l in b.get('lines', [])
                            if l['spans'] and max(s['size'] for s in l['spans']) >= a.min_size)]:
                if txt:
                    print('PDF%3d | %4.1fpt | %s' %
                          (i + 1, max(s['size'] for s in l['spans']), txt))
        return

    if not a.entries:
        sys.exit('需要 --entries，或用 --scan 先导出标题候选')

    cfg = json.load(open(a.entries, encoding='utf-8'))
    entries = cfg['entries'] if isinstance(cfg, dict) else cfg
    if a.offset == 'auto':
        offset, how = detect_offset(doc, idx, entries)
    else:
        offset, how = int(a.offset), '手工指定'
    print('印刷页码偏移 %+d（%s）' % (offset, how))

    before = annot_sig(doc)
    color = hex_to_rgb(a.color)
    added, missing, moved = [], [], []

    for e in entries:
        text = e['text']
        pno = e.get('pdfPage') or (int(e['page']) + offset)
        line = idx.get(pno, {}).get(norm(text))
        if line is None:
            hits = [p for p, d in idx.items() if norm(text) in d]
            (moved if hits else missing).append((e.get('page'), text, hits))
            continue
        if not a.dry_run:
            page = doc[pno - 1]          # 必须持有 page 引用，否则 annot 会脱离页面
            an = page.add_highlight_annot(line_rect(line))
            an.set_colors(stroke=color)
            an.set_opacity(1.0)
            an.set_info(title=IDX_TITLE, content='')
            an.update()
        added.append((e.get('page'), text))

    print('条目 %d | 命中 %d | 页码不符 %d | 未找到 %d'
          % (len(entries), len(added), len(moved), len(missing)))
    for p, t, h in moved:
        print('  [页码不符] 声明第%s页，实际 PDF 第%s页：%s' % (p, h, t))
    for p, t, _ in missing:
        print('  [未找到] 第%s页：%s（该标题不在任何页，检查文字是否与 PDF 一致）' % (p, t))

    if a.dry_run:
        return

    out = a.out or re.sub(r'\.pdf$', '', a.pdf, flags=re.I) + '_索引标注.pdf'
    doc.save(out, garbage=0, deflate=True)
    doc.close()

    chk = pymupdf.open(out)
    after = annot_sig(chk)
    total = sum(len(list(p.annots() or [])) for p in chk)
    hl = sum(1 for p in chk for an in (p.annots() or [])
             if an.type[1] == 'Highlight' and an.info.get('title') == IDX_TITLE)
    print('→ %s' % out)
    print('原有批注 %d → %d 条（%s）| 总批注 %d | 索引高亮 %d'
          % (len(before), len(after),
             '完全一致' if before == after else '★有差异，需人工核查', total, hl))
    if before != after:
        sys.exit(2)


if __name__ == '__main__':
    main()
