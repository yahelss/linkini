"""Conservative checks of common module and browser URL references. No JS execution."""
import re
import json

SKIP = r'(?:\s|/\*.*?\*/|//[^\n]*\n)*'
TOKEN = re.compile(r'''//[^\n]*|/\*.*?\*/|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`|(?<![\w$])(?:fetch|import|from|export|Worker|SharedWorker|URL)(?![\w$])''',re.S)
OPEN = re.compile(SKIP+r'\('+SKIP,re.S)
SPACES = re.compile(SKIP,re.S)
STR = re.compile(r"""(?P<q>['"`])(?P<v>(?:\\.|(?!(?P=q)).)*)(?P=q)""", re.S)
POSSIBLE = re.compile(r'\b(?:fetch|import|Worker|SharedWorker)\s*(?:/|\(|["\x27`{*]|[\w$])|\b(?:from\s*["\x27]|import\.meta\.url)')

def script_urls(source):
    if not POSSIBLE.search(source):
        return
    for m in TOKEN.finditer(source):
        what=m[0]
        if what[0] in ('/', '"', "'", '`') or what=='export':
            continue
        start=SPACES.match(source,m.end()).end()
        call=OPEN.match(source,m.end())
        if not call and what not in ('import','from'):
            continue
        if not call and what=='from' and not re.search(r'\b(import|export)\b[^;]*$',source[max(0,start-2000):start]):
            continue
        if call:
            start=call.end()
        s=STR.match(source,start)
        if not s:
            if call and what in ('fetch','import','Worker','SharedWorker'):
                if not re.match(r'new\s+URL\s*\(',source[start:start+48]):
                    yield 'unknown',what
            continue
        val=s['v']
        end=SPACES.match(source,s.end()).end()
        if what=='URL' and not re.match(r',\s*import\.meta\.url\s*\)', source[end:end+100]):
            continue
        if (s['q']=='`' and '${' in val) or (call and source[end:end+1] not in (',',')')):
            yield 'unknown',what
            continue
        if '\\' in val:
            try:val=json.loads('"'+val+'"')
            except ValueError:
                yield 'unknown',what
                continue
        yield ('document' if what in ('fetch','Worker','SharedWorker') else 'module'),val
