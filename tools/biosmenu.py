#!/usr/bin/env python3
"""Rebuild the AMI Aptio 4 setup menu tree from the Setup module's HII data.

Usage:
  biosmenu.py SETUP_HII.bin [--efivars DIR] [--var NAME=FILE ...]
              [--assume NAME:OFFSET=VALUE ...] [--md OUT.md]

SETUP_HII.bin  body of the Setup module's AMI HII section
               (GUID 97E409E6-4CC1-11D9-81F6-000000000000, from uefiextract).
--efivars DIR  read current variable values from efivarfs (default
               /sys/firmware/efi/efivars); a varstore is matched by name+GUID.
--var          use a saved efivarfs copy (4-byte attributes + data) instead.
--assume       force one byte of a varstore that can't be read from the OS,
               e.g. SystemAccess:0=0 or NBPlatformData:8=0.

The menu is walked from each formset's first form along its "goto" items, so
the output follows the real menu. Every item gets a status computed from its
suppress/gray-out conditions (and those of the gotos leading to it):
  shown      visible with the current values
  MSI        hidden only because MSIHiddenFun == 1
  hidden     hidden by another condition that is true now
  maybe      depends on a value the OS can't read
  gray       visible but grayed out
  never      suppressed unconditionally (SUPPRESS if TRUE)
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ifrdump import parse_strings, guid  # noqa: E402

COND = {0x0A: 'SUPPRESS', 0x19: 'GRAYOUT', 0x1E: 'DISABLE'}
EXPR = set(range(0x12, 0x18)) | {0x2A, 0x2B} | set(range(0x2F, 0x5B)) | {0x5E}
BIN = {0x15: 'and', 0x16: 'or', 0x2F: '==', 0x30: '!=', 0x31: '>', 0x32: '>=',
       0x33: '<', 0x34: '<=', 0x35: '&', 0x36: '|', 0x38: '<<', 0x39: '>>',
       0x3A: '+', 0x3B: '-', 0x3C: '*', 0x3D: '/', 0x3E: '%'}
QOPS = {0x05: 'oneof', 0x06: 'checkbox', 0x07: 'numeric', 0x08: 'password',
        0x0F: 'goto', 0x1A: 'date', 0x1B: 'time', 0x1C: 'string', 0x23: 'list'}
U = None  # unknown
TITLE = ['MSI GT60 2OC/2OD setup menu (BIOS E16F4IMS.51A)']


class Item:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FormSet:
    pass


def parse_formset(d, off, S):
    ln = d[off] | d[off + 1] << 8 | d[off + 2] << 16
    p, end = off + 4, off + ln
    fs = FormSet()
    fs.varstores, fs.questions, fs.forms, fs.order = {}, {}, {}, []
    stack, cur_form, cur_q, collecting = [], None, None, None

    def conds():
        return [(e['kind'], e['expr']) for e in stack if e.get('kind')]

    while p < end:
        op = d[p]; l = d[p + 1] & 0x7F; scope = d[p + 1] >> 7
        body = d[p + 2:p + l]
        if collecting is not None and op not in EXPR and op != 0x29:
            collecting = None
        entry = {'op': op}
        if op == 0x0E:
            fs.guid = guid(body); fs.title = S(struct.unpack_from('<H', body, 16)[0])
        elif op == 0x24:
            vid, size = struct.unpack_from('<HH', body, 16)
            fs.varstores[vid] = (body[20:].split(b'\0')[0].decode('ascii', 'replace'), guid(body), size)
        elif op == 0x26:
            vid, = struct.unpack_from('<H', body)
            size = struct.unpack_from('<H', body, 22)[0] if len(body) >= 24 else 0
            name = body[24:].split(b'\0')[0].decode('ascii', 'replace') if len(body) > 24 else '?'
            fs.varstores[vid] = (name, guid(body[2:]), size)
        elif op == 0x01:
            fid, title = struct.unpack_from('<HH', body)
            cur_form = Item(fid=fid, title=S(title), items=[])
            fs.forms[fid] = cur_form; fs.order.append(fid)
        elif op in (0x02, 0x03) and cur_form is not None:
            prompt, hlp = struct.unpack_from('<HH', body)
            cur_form.items.append(Item(kind='sub' if op == 0x02 else 'text', prompt=S(prompt),
                                       help=S(hlp), conds=conds()))
        elif op in QOPS and cur_form is not None:
            prompt, hlp, qid, vid, voff, qflags = struct.unpack_from('<HHHHHB', body)
            q = Item(kind=QOPS[op], prompt=S(prompt), help=S(hlp), qid=qid, vid=vid, off=voff,
                     size=1, opts=[], default=None, extra='', conds=conds(), target=None)
            if op in (0x05, 0x07):
                q.size = 1 << (body[11] & 3)
                if op == 0x07:
                    f = {1: 'B', 2: 'H', 4: 'I', 8: 'Q'}[q.size]
                    mn, mx, st = struct.unpack_from('<3' + f, body, 12)
                    q.extra = '%d..%d step %d' % (mn, mx, st)
            elif op == 0x06:
                q.default = body[11] & 1
            elif op == 0x0F:
                q.size = 0; q.target = struct.unpack_from('<H', body, 11)[0]
            elif op in (0x08, 0x1C):
                mn, mx = struct.unpack_from('<BB', body, 11) if op == 0x1C else struct.unpack_from('<HH', body, 11)
                q.size = 0; q.extra = 'length %d..%d' % (mn, mx)
            elif op in (0x1A, 0x1B, 0x23):
                q.size = 0
            fs.questions.setdefault(qid, q)
            cur_form.items.append(q)
            cur_q = q
        elif op == 0x09 and cur_q is not None:
            opt, fl, ty = struct.unpack_from('<HBB', body)
            f = {0: 'B', 1: 'H', 2: 'I', 3: 'Q', 4: 'B'}.get(ty, 'B')
            val, = struct.unpack_from('<' + f, body, 4)
            cur_q.opts.append((val, S(opt)))
            if fl & 0x10 or cur_q.kind == 'numeric':
                cur_q.default = val
        elif op == 0x5B and cur_q is not None:  # DEFAULT
            did, ty = struct.unpack_from('<HB', body)
            if did == 0 and ty <= 3:
                cur_q.default = int.from_bytes(body[3:3 + (1 << ty)], 'little')
        elif op in COND:
            entry['kind'] = COND[op]; entry['expr'] = []
            collecting = entry
        elif op in EXPR and collecting is not None:
            e = collecting['expr']
            if op == 0x12:
                qid, val = struct.unpack_from('<HH', body); e.append(('eq', qid, (val,)))
            elif op == 0x14:
                qid, n = struct.unpack_from('<HH', body)
                e.append(('eq', qid, struct.unpack_from('<%dH' % n, body, 4)))
            elif op == 0x13:
                e.append(('qq',) + struct.unpack_from('<HH', body))
            elif op == 0x40:
                e.append(('qref', struct.unpack_from('<H', body)[0]))
            elif op == 0x46:
                e.append(('const', 1, 'b'))
            elif op == 0x47:
                e.append(('const', 0, 'b'))
            elif op in (0x42, 0x43, 0x44, 0x45):
                e.append(('const', int.from_bytes(body, 'little')))
            elif op == 0x52:
                e.append(('const', 0))
            elif op == 0x53:
                e.append(('const', 1))
            elif op == 0x17:
                e.append(('not',))
            elif op in BIN:
                e.append(('bin', BIN[op]))
            else:
                e.append(('const', U))
        if op == 0x29:
            if collecting is not None and stack and stack[-1] is collecting:
                collecting = None
            if stack:
                top = stack.pop()
                if top['op'] in QOPS:
                    cur_q = None
                if top['op'] == 0x01:
                    cur_form = None
        elif scope:
            stack.append(entry)
        p += l
    return fs


class Values:
    def __init__(self, efivars, files, assume):
        self.efivars, self.files, self.assume = efivars, files, assume
        self.cache = {}

    def var(self, name, g):
        k = (name, g)
        if k not in self.cache:
            data = None
            if name in self.files:
                data = self.files[name]
            elif self.efivars:
                f = os.path.join(self.efivars, '%s-%s' % (name, g.lower()))
                try:
                    with open(f, 'rb') as fh:
                        data = fh.read()[4:]
                except OSError:
                    pass
            if name in self.assume:
                data = bytearray(data or b'')
                for o, v in self.assume[name].items():
                    if len(data) <= o:
                        data.extend(b'\0' * (o + 1 - len(data)))
                    data[o] = v
                data = bytes(data)
            self.cache[k] = data
        return self.cache[k]

    def q(self, fs, q):
        name, g, _ = fs.varstores.get(q.vid, ('?', '', 0))
        d = self.var(name, g)
        if d is None or q.size == 0 or q.off + q.size > len(d):
            return U
        return int.from_bytes(d[q.off:q.off + q.size], 'little')


def evaluate(expr, fs, vals, override=None):
    st = []
    for t in expr:
        k = t[0]
        if k == 'eq':
            q = fs.questions.get(t[1])
            v = U if q is None else (override(fs, q) if override else None)
            if v is None:
                v = U if q is None else vals.q(fs, q)
            st.append(U if v is U else int(v in t[2]))
        elif k == 'qref':
            q = fs.questions.get(t[1])
            st.append(U if q is None else vals.q(fs, q))
        elif k == 'qq':
            a, b = fs.questions.get(t[1]), fs.questions.get(t[2])
            va = U if a is None else vals.q(fs, a); vb = U if b is None else vals.q(fs, b)
            st.append(U if U in (va, vb) else int(va == vb))
        elif k == 'const':
            st.append(t[1])
        elif k == 'not':
            a = st.pop() if st else U
            st.append(U if a is U else int(not a))
        elif k == 'bin':
            b = st.pop() if st else U; a = st.pop() if st else U
            o = t[1]
            if o == 'and':
                st.append(0 if 0 in (a, b) else (U if U in (a, b) else 1))
            elif o == 'or':
                st.append(1 if (a not in (0, U) or b not in (0, U)) else (U if U in (a, b) else 0))
            elif U in (a, b):
                st.append(U)
            else:
                st.append(int(eval('a %s b' % o)) if o in ('==', '!=', '>', '>=', '<', '<=') else
                          int(eval('a %s b' % o)))
    return st[-1] if st else U


def render(expr, fs):
    st = []
    for t in expr:
        k = t[0]
        if k in ('eq', 'qref'):
            q = fs.questions.get(t[1])
            nm = '%s[%#x]' % (fs.varstores.get(q.vid, ('?',))[0], q.off) if q else 'Q%d' % t[1]
            if k == 'qref':
                st.append(nm)
            elif len(t[2]) == 1:
                st.append('%s == %d' % (nm, t[2][0]))
            else:
                st.append('%s in {%s}' % (nm, ','.join(map(str, t[2]))))
        elif k == 'qq':
            st.append('Q%d == Q%d' % (t[1], t[2]))
        elif k == 'const':
            st.append('?' if t[1] is None else ({1: 'TRUE', 0: 'FALSE'}[t[1]] if len(t) > 2 else str(t[1])))
        elif k == 'not':
            st.append('not (%s)' % (st.pop() if st else '?'))
        elif k == 'bin':
            b = st.pop() if st else '?'; a = st.pop() if st else '?'
            st.append('(%s %s %s)' % (a, t[1], b))
    s = st[-1] if st else '?'
    return s[1:-1] if s.startswith('(') and s.endswith(')') else s


def status_of(conds, fs, vals):
    """Return (status, list of condition strings that matter)."""
    msi_off = lambda f, q: 0 if fs.varstores.get(q.vid, ('',))[0] == 'MSIHiddenFun' else None
    sup = []; gray = False; why = []
    for kind, expr in conds:
        r = evaluate(expr, fs, vals)
        txt = render(expr, fs)
        if kind == 'GRAYOUT':
            if r == 1:
                gray = True
            continue
        if expr == [('const', 1, 'b')]:
            sup.append('never'); why.append('SUPPRESS if TRUE'); continue
        if r == 1:
            r2 = evaluate(expr, fs, vals, override=msi_off)
            sup.append('MSI' if r2 == 0 else 'hidden'); why.append(txt)
        elif r is U:
            sup.append('maybe'); why.append(txt)
    for s in ('never', 'hidden', 'MSI', 'maybe'):
        if s in sup:
            return s, why
    return ('gray' if gray else 'shown'), why


def combine(parent, own):
    rank = ['shown', 'gray', 'maybe', 'MSI', 'hidden', 'never']
    return parent if rank.index(parent) > rank.index(own) else own


def fmt_val(q, v):
    if v is U:
        return ''
    for val, name in q.opts:
        if val == v:
            return '%s (%d)' % (name, v)
    if q.kind == 'checkbox':
        return 'on (1)' if v else 'off (0)'
    return str(v)


def md_escape(s):
    return (s or '').replace('|', '\\|').replace('\n', ' ').strip()


def main():
    a = sys.argv[1:]
    hii = open(a[0], 'rb').read()
    efivars, files, assume, mdout = '/sys/firmware/efi/efivars', {}, {}, None
    i = 1
    while i < len(a):
        if a[i] == '--efivars':
            efivars = a[i + 1]; i += 2
        elif a[i] == '--var':
            n, f = a[i + 1].split('=', 1); files[n] = open(f, 'rb').read()[4:]; i += 2
        elif a[i] == '--assume':
            n, rest = a[i + 1].split(':', 1); o, v = rest.split('=')
            assume.setdefault(n, {})[int(o, 0)] = int(v, 0); i += 2
        elif a[i] == '--title':
            TITLE[0] = a[i + 1]; i += 2
        elif a[i] == '--md':
            mdout = a[i + 1]; i += 2
        else:
            sys.exit('unknown argument ' + a[i])
    vals = Values(efivars, files, assume)

    strings, offs, j = None, [], 0
    while j < len(hii) - 60:
        ln = hii[j] | hii[j + 1] << 8 | hii[j + 2] << 16; t = hii[j + 3]
        if t == 4 and hii[j + 46:j + 51] == b'en-US' and strings is None:
            strings = parse_strings(hii, j); j += ln; continue
        if t == 2 and hii[j + 4] == 0x0E and 0x20 < ln <= len(hii) - j:
            offs.append(j); j += ln; continue
        j += 1
    S = lambda sid: strings.get(sid, '') if sid else ''
    formsets = [parse_formset(hii, o, S) for o in offs]

    out = []
    w = out.append
    counts = {}
    rows_all = []
    outline = []

    def walk(fs, fid, path, inherited, seen):
        form = fs.forms.get(fid)
        if form is None or fid in seen:
            return
        seen = seen | {fid}
        title = ' › '.join(path)
        nset = sum(1 for it in form.items if it.kind not in ('sub', 'text', 'goto'))
        anchor = title.lower()
        outline.append((len(path) - 1, path[-1] or '(untitled)', inherited, nset, title))
        w('\n### %s\n' % title)
        w('<sub>form %#x · page status: **%s**</sub>\n' % (fid, inherited))
        w('| Item | Status | Variable | Current | Options (default ★) | Condition |')
        w('|---|---|---|---|---|---|')
        subs = []
        for it in form.items:
            st, why = status_of(it.conds, fs, vals)
            st = combine(inherited, st)
            cond = md_escape('; '.join(why))
            if it.kind == 'sub':
                if it.prompt.strip():
                    w('| **%s** | %s | | | | %s |' % (md_escape(it.prompt), st, cond))
                continue
            if it.kind == 'text':
                if it.prompt.strip():
                    w('| %s *(info)* | %s | | | | %s |' % (md_escape(it.prompt), st, cond))
                continue
            counts[st] = counts.get(st, 0) + 1
            if it.kind == 'goto':
                w('| → **%s** | %s | form %#x | | | %s |' % (md_escape(it.prompt), st, it.target, cond))
                subs.append((it, st))
                continue
            vs = fs.varstores.get(it.vid, ('?',))[0]
            loc = '%s[%#x]' % (vs, it.off) + ('/%d' % it.size if it.size > 1 else '')
            cur = fmt_val(it, vals.q(fs, it)) if it.size else ''
            if it.kind == 'numeric':
                d = it.default if it.default is not None else next((v for v, n in it.opts), None)
                opts = 'number ' + it.extra + ('' if d is None else ', default %d' % d)
            elif it.opts:
                opts = ', '.join(('★' if v == it.default else '') + '%s=%d' % (md_escape(n), v) for v, n in it.opts)
            elif it.kind == 'checkbox':
                opts = 'checkbox, default %s' % ('on' if it.default else 'off')
            else:
                opts = it.kind + (' ' + it.extra if it.extra else '') + \
                    (', default %d' % it.default if it.default is not None else '')
            w('| %s | %s | %s | %s | %s | %s |' % (md_escape(it.prompt) or '(unnamed)', st, loc,
                                                 md_escape(cur), opts, cond))
            rows_all.append((fs.title, title, it.prompt, st, loc, cur))
        for it, st in subs:
            if it.target != fid:
                walk(fs, it.target, path + [it.prompt.strip()], st, seen)
        return seen

    reached_all = {}
    for fs in formsets:
        w('\n## %s\n' % fs.title)
        root = fs.order[0]
        reached = set()

        def collect(fid, acc):
            if fid in acc or fid not in fs.forms:
                return
            acc.add(fid)
            for it in fs.forms[fid].items:
                if getattr(it, 'kind', '') == 'goto':
                    collect(it.target, acc)
        collect(root, reached)
        walk(fs, root, [fs.title], 'shown', set())
        orphans = [f for f in fs.order if f not in reached]
        if orphans:
            w('\n#### %s: forms not reachable from the menu\n' % fs.title)
            w('These are never shown (AMI uses some of them only to hold defaults).\n')
            for f in orphans:
                walk(fs, f, [fs.title, '(unreachable) ' + (fs.forms[f].title or 'form %#x' % f)], 'never', set())

    head = ['# ' + TITLE[0], '',
            'Generated by `tools/biosmenu.py` from the Setup module\'s HII data and the',
            'current EFI variables. Status legend:', '',
            '| Status | Meaning |', '|---|---|',
            '| shown | visible in the BIOS with the current values |',
            '| gray | visible but grayed out |',
            '| MSI | hidden only because `MSIHiddenFun` = 1 (MSI\'s simplified menu; set it to 2 to show them, see README) |',
            '| hidden | hidden by another condition that is true now (hardware, other setting) |',
            '| maybe | depends on a value the OS can\'t read (volatile platform data) |',
            '| never | never shown (`SUPPRESS if TRUE` or a form with no menu entry) |', '',
            '"Variable" is varstore[byte offset]/size. `Setup` is EFI variable',
            '`Setup-ec87d643-eba4-4bb5-a1e5-3f3e36b20da9`. Current values come from',
            'efivarfs; volatile varstores can\'t be read from the OS and show no value.', '',
            'Settings by status: ' + ', '.join('%s %d' % (k, counts.get(k, 0))
                                             for k in ('shown', 'gray', 'MSI', 'hidden', 'maybe', 'never')),
            '']
    ol = ['## Menu outline', '',
          'Pages in menu order with their status and number of settings.', '']
    for depth, name, st, n, full in outline:
        if depth == 0:
            ol.append('- **%s**%s' % (name, '' if st == 'shown' else ' — %s' % st))
        else:
            ol.append('%s- %s — %s, %d setting%s' % ('  ' * depth, name, st, n, '' if n == 1 else 's'))
    text = '\n'.join(head + ol + out) + '\n'
    if mdout:
        open(mdout, 'w').write(text)
    else:
        sys.stdout.write(text)


if __name__ == '__main__':
    main()
