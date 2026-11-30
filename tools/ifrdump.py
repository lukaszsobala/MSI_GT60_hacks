#!/usr/bin/env python3
"""Minimal UEFI HII/IFR dumper for AMI Aptio 4 setup modules.

Usage: ifrdump.py HII_SECTION.bin [--var NAME=FILE ...]

HII_SECTION.bin is the raw body of the Setup module's HII section
(AMI GUID 97E409E6-4CC1-11D9-81F6-000000000000, as extracted by uefiextract).
--var Setup=setup.var gives an efivarfs copy (4-byte attributes + data) so the
current value of each question in that varstore is shown next to it.

Prints every form, question (offset, size, options, default, current value)
and the suppress/gray-out/disable conditions in effect.
"""
import struct
import sys

# --- string package -------------------------------------------------------

def parse_strings(d, off):
    ln = d[off] | d[off + 1] << 8 | d[off + 2] << 16
    hdr_size, info_off = struct.unpack_from('<II', d, off + 4)
    p = off + info_off
    end = off + ln
    sid = 1
    out = {}
    while p < end:
        t = d[p]; p += 1
        if t == 0x00:  # END
            break
        elif t == 0x14:  # STRING_UCS2
            q = p
            while d[q:q + 2] != b'\0\0':
                q += 2
            out[sid] = d[p:q].decode('utf-16-le', 'replace'); sid += 1; p = q + 2
        elif t == 0x15:  # STRINGS_UCS2
            n, = struct.unpack_from('<H', d, p); p += 2
            for _ in range(n):
                q = p
                while d[q:q + 2] != b'\0\0':
                    q += 2
                out[sid] = d[p:q].decode('utf-16-le', 'replace'); sid += 1; p = q + 2
        elif t == 0x21:  # SKIP1
            sid += d[p]; p += 1
        elif t == 0x22:  # SKIP2
            sid += struct.unpack_from('<H', d, p)[0]; p += 2
        elif t == 0x30:  # DUPLICATE
            out[sid] = out.get(struct.unpack_from('<H', d, p)[0], '?'); sid += 1; p += 2
        elif t == 0x10:  # EXT1
            p += d[p + 1] - 1
        elif t == 0x11:  # EXT2
            p += struct.unpack_from('<H', d, p + 1)[0] - 1
        elif t == 0x12:  # EXT4
            p += struct.unpack_from('<I', d, p + 1)[0] - 1
        else:
            raise ValueError('unknown SIBT %#x at %#x' % (t, p - 1))
    return out

# --- IFR ------------------------------------------------------------------

def guid(b):
    a, b2, c = struct.unpack_from('<IHH', b)
    r = b[8:16]
    return '%08X-%04X-%04X-%s-%s' % (a, b2, c, r[:2].hex().upper(), r[2:].hex().upper())

COND = {0x0A: 'SUPPRESS', 0x19: 'GRAYOUT', 0x1E: 'DISABLE'}
EXPR = set(range(0x12, 0x18)) | {0x2A, 0x2B} | set(range(0x2F, 0x5B)) | {0x5E}
BIN = {0x15: 'and', 0x16: 'or', 0x2F: '==', 0x30: '!=', 0x31: '>', 0x32: '>=',
       0x33: '<', 0x34: '<=', 0x35: '&', 0x36: '|', 0x38: '<<', 0x39: '>>',
       0x3A: '+', 0x3B: '-', 0x3C: '*', 0x3D: '/', 0x3E: '%'}


class Q:
    pass


def parse_form(d, off, strings):
    ln = d[off] | d[off + 1] << 8 | d[off + 2] << 16
    p, end = off + 4, off + ln
    S = lambda i: strings.get(i, '#%d' % i)
    items = []          # (kind, data, conds, form)
    varstores = {}
    questions = {}      # qid -> Q
    forms = {}
    refs = []
    stack = []          # entries: dict(op, cond, expr(list) or None)
    cur_form = None
    cur_q = None
    formset = None
    collecting = None   # cond entry whose expression is being built

    def finish_expr(e):
        st = []
        for tok in e['expr']:
            k = tok[0]
            if k == 'val':
                st.append(tok[1])
            elif k == 'not':
                st.append('not(%s)' % (str(st.pop()) if st else '?',))
            elif k == 'bin':
                b = st.pop() if st else '?'; a = st.pop() if st else '?'
                st.append('(%s %s %s)' % (a, tok[1], b))
            else:
                st.append(tok[1])
        e['cond'] = ' ; '.join(map(str, st)) if st else '?'
        e['expr'] = None

    def active():
        return [(e['kind'], e['cond']) for e in stack if e.get('kind')]

    while p < end:
        op = d[p]; l = d[p + 1] & 0x7F; scope = d[p + 1] >> 7
        body = d[p + 2:p + l]
        if collecting is not None and op not in EXPR and op != 0x29:
            finish_expr(collecting); collecting = None
        entry = {'op': op}
        if op == 0x0E:
            formset = (guid(body), S(struct.unpack_from('<H', body, 16)[0]))
        elif op == 0x24:
            g = guid(body); vid, size = struct.unpack_from('<HH', body, 16)
            name = body[20:].split(b'\0')[0].decode('ascii', 'replace')
            varstores[vid] = (name, g, size)
        elif op == 0x26:
            vid, = struct.unpack_from('<H', body, 0); g = guid(body[2:])
            size, = struct.unpack_from('<H', body, 22) if len(body) >= 24 else (0,)
            name = body[24:].split(b'\0')[0].decode('ascii', 'replace') if len(body) > 24 else '?'
            varstores[vid] = (name, g, size)
        elif op == 0x01:
            fid, title = struct.unpack_from('<HH', body)
            cur_form = (fid, S(title)); forms[fid] = S(title)
            items.append(('form', cur_form, active(), cur_form))
        elif op in (0x02, 0x03):
            prompt, = struct.unpack_from('<H', body)
            items.append(('text', S(prompt), active(), cur_form))
        elif op in (0x05, 0x06, 0x07, 0x08, 0x0F, 0x1A, 0x1B, 0x1C, 0x23):
            prompt, hlp, qid, vid, voff, qflags = struct.unpack_from('<HHHHHB', body)
            q = Q(); q.op = op; q.prompt = S(prompt); q.help = S(hlp); q.qid = qid
            q.vid = vid; q.off = voff; q.opts = []; q.size = 1; q.form = cur_form
            q.conds = active(); q.extra = ''
            if op in (0x05, 0x07):
                fl = body[11]; q.size = 1 << (fl & 3)
                n = q.size
                fmt = {1: 'B', 2: 'H', 4: 'I', 8: 'Q'}[n]
                if op == 0x07:
                    mn, mx, stp = struct.unpack_from('<3' + fmt, body, 12)
                    q.extra = 'min %d max %d step %d' % (mn, mx, stp)
            elif op == 0x0F:
                q.size = 0
                fid, = struct.unpack_from('<H', body, 11)
                q.extra = 'goto form %#x' % fid
                refs.append((fid, q))
            questions[qid] = q
            items.append(('q', q, q.conds, cur_form))
            cur_q = q
        elif op == 0x09:
            opt, fl, ty = struct.unpack_from('<HBB', body)
            fmt = {0: 'B', 1: 'H', 2: 'I', 3: 'Q', 4: 'B'}.get(ty, 'B')
            val, = struct.unpack_from('<' + fmt, body, 4)
            if cur_q is not None:
                cur_q.opts.append((val, S(opt), fl))
        elif op in COND:
            entry['kind'] = COND[op]; entry['expr'] = []; entry['cond'] = ''
            collecting = entry
        elif op in EXPR and collecting is not None:
            e = collecting['expr']
            if op == 0x12:
                qid, val = struct.unpack_from('<HH', body)
                e.append(('val', ('Q', qid, '==', val)))
            elif op == 0x14:
                qid, n = struct.unpack_from('<HH', body)
                vals = struct.unpack_from('<%dH' % n, body, 4)
                e.append(('val', ('Q', qid, 'in', vals)))
            elif op == 0x13:
                a, b = struct.unpack_from('<HH', body)
                e.append(('val', ('QQ', a, b)))
            elif op == 0x46:
                e.append(('val', 'TRUE'))
            elif op == 0x47:
                e.append(('val', 'FALSE'))
            elif op == 0x40:
                e.append(('val', ('Q', struct.unpack_from('<H', body)[0], 'value', None)))
            elif op in (0x42, 0x43, 0x44, 0x45):
                e.append(('val', str(int.from_bytes(body, 'little'))))
            elif op == 0x52:
                e.append(('val', '0'))
            elif op == 0x53:
                e.append(('val', '1'))
            elif op == 0x17:
                e.append(('not',))
            elif op in BIN:
                e.append(('bin', BIN[op]))
            else:
                e.append(('val', 'op%#x' % op))
        if op == 0x29:
            if collecting is not None and stack and stack[-1] is collecting:
                finish_expr(collecting); collecting = None
            if stack:
                top = stack.pop()
                if top['op'] in (0x05, 0x06, 0x07, 0x0F, 0x23):
                    cur_q = None
                if top['op'] == 0x01:
                    cur_form = None
        elif scope:
            stack.append(entry)
        p += l
    return formset, varstores, questions, forms, refs, items


FALLBACK = {}


def fmt_cond(c, questions, varstores):
    def one(t):
        if isinstance(t, tuple) and t and t[0] == 'Q':
            q = questions.get(t[1]) or FALLBACK.get(t[1])
            nm = ('%s[%#x]' % (q.vsname, q.off)) if q else 'Q%d' % t[1]
            if t[2] == 'value':
                return nm
            return '%s %s %s' % (nm, t[2], t[3])
        if isinstance(t, tuple) and t and t[0] == 'QQ':
            return 'Q%#x == Q%#x' % (t[1], t[2])
        return str(t)
    import re
    # conditions were stringified from tuples; re-render tuple reprs
    return re.sub(r"\('Q', (\d+), '([^']+)', (\([^)]*\)|[^,)]+)\)",
                  lambda m: one(('Q', int(m.group(1)), m.group(2), m.group(3))), c)


def main():
    a = sys.argv[1:]
    hii = open(a[0], 'rb').read()
    cur = {}
    if '--var' in a:
        for spec in a[a.index('--var') + 1:]:
            n, f = spec.split('=', 1)
            cur[n] = open(f, 'rb').read()[4:]
    strings = None
    forms_pk = []
    i = 0
    while i < len(hii) - 60:
        ln = hii[i] | hii[i + 1] << 8 | hii[i + 2] << 16; t = hii[i + 3]
        if t == 4 and hii[i + 46:i + 51] == b'en-US' and strings is None:
            strings = parse_strings(hii, i); i += ln; continue
        if t == 2 and hii[i + 4] == 0x0E and 0x20 < ln <= len(hii) - i:
            forms_pk.append(i); i += ln; continue
        i += 1
    allq = {}
    parsed = []
    for off in forms_pk:
        r = parse_form(hii, off, strings)
        parsed.append(r)
        for qid, q in r[2].items():
            q.vsname = r[1].get(q.vid, ('?',))[0]
    for formset, varstores, questions, forms, refs, items in parsed:
        referenced = {fid for fid, _ in refs}
        print('=' * 78)
        print('FORMSET %s  "%s"' % formset)
        for vid, (n, g, sz) in sorted(varstores.items()):
            print('  varstore %#x %s %s size %#x' % (vid, n, g, sz))
        for kind, data, conds, form in items:
            cs = ''.join('  [%s if %s]' % (k, fmt_cond(c, questions, varstores)) for k, c in conds)
            if kind == 'form':
                fid, title = data
                print('\n-- FORM %#x "%s"%s%s' % (fid, title,
                      '' if fid in referenced or fid == 1 else '  (no goto to this form here)', cs))
            elif kind == 'text':
                print('   . %s%s' % (data, cs))
            else:
                q = data
                vs = varstores.get(q.vid, ('?', '', 0))[0]
                curv = ''
                if q.size and vs in cur and q.off + q.size <= len(cur[vs]):
                    curv = ' cur=%#x' % int.from_bytes(cur[vs][q.off:q.off + q.size], 'little')
                kindname = {5: 'oneof', 6: 'checkbox', 7: 'numeric', 8: 'password', 0x0F: 'goto',
                            0x1A: 'date', 0x1B: 'time', 0x1C: 'string', 0x23: 'list'}[q.op]
                loc = '' if q.op == 0x0F else ' %s[%#x]/%d' % (vs, q.off, q.size)
                print('   * %s "%s"%s%s %s%s' % (kindname, q.prompt, loc, curv, q.extra, cs))
                if q.opts:
                    print('       ' + ', '.join('%s=%#x%s' % (n, v, '*' if f & 0x10 else '')
                                                for v, n, f in q.opts))


if __name__ == '__main__':
    main()
