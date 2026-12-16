"""Conservative offline checks. Never return matched values."""
import re
import html
from urllib.parse import unquote
from static_check import SENSITIVE, Stop

RULES = {
 'private key or access key': rb'-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\b(?:YCAJ|AQVN|y[0-9]_|t1\.)[\w.-]{25,}',
 'service token': rb'\b(?:gh[pousr]_|github_pat_|sk-(?:proj-)?|ya29\.|xox[baprs]-|dapi|glpat-|AIza)[a-zA-Z0-9_.-]{24,}|\beyJ[\w-]{10,}\.[\w-]{9,}\.[\w-]{8,}',
 'auth header': rb'\b(?:bearer|oauth|basic)\s+[a-z0-9+_/=.-]{16,}|\b(?:session_id|sessionid|yandex_login|sessionid2|session_cookie)=[a-z0-9+_/%:|=.-]{12,}',
 'credential assignment': rb'''(?<![a-z0-9_])(?:(?:aws|yc|github|cloud|oauth|iam|auth|access|refresh|session|client|api|secret|private|x)[_-]?){0,3}(?:token|secret|api[_-]?key|private[_-]?key|access[_-]?key(?:[_-]?id)?|password|passwd|authorization|cookie)[\x22\x27]?\s*[:=]\s*[\x22\x27\x60]?[a-z0-9+_/=%:|.-]{8,}''',
 'signed URL':rb'(?i)(?:[?&]|&amp;)(?:x-amz-(?:signature|credential|security-token)|signature|awsaccesskeyid)=[a-z0-9%/_+-]{12,}',
 'URL password': rb'\b(?:https?|postgres(?:ql)?|mysql|redis|amqp)://[^\s/@:]{1,60}:[^\s/@]{3,}@'
}
MATCHERS={k:re.compile(v,re.I) for k,v in RULES.items()}
def findings(data):
    data=re.sub(rb'\b[A-Za-z_$][\w$]*\.Password=\x22password\x22(?=[,;)])',b' ',data)
    data=re.sub(rb'''\b(?:TOKEN = re\.compile|token:[ ]*['"]--g-[a-zA-Z0-9_-]+|token=[a-zA-Z_$][a-zA-Z0-9_$]*\[)''', b' ',data)
    return [k for k,p in MATCHERS.items() if p.search(data)]

def guard(data):
    if findings(data) or SENSITIVE.search(data):
        raise Stop('В HTML есть признаки ключа, пароля или подписанной ссылки. Публикация отменена.')
    text=data.decode('utf-8-sig')
    normalized=unquote(html.unescape(text)).replace(chr(92)+'"', '"').replace(chr(92)+'/', '/')
    if normalized!=text and (findings(normalized.encode()) or SENSITIVE.search(normalized.encode())):
        raise Stop('В HTML есть признаки скрытых данных доступа. Публикация отменена.')
    # Disallow executable pages embedded in data URIs, session reads and form relays.
    unsafe = re.compile(r"""document\s*(?:\.\s*cookie|\[\s*['"]cookie)|\b(?:localStorage|sessionStorage)\s*(?:\.getItem\s*\(|\[)\s*['"][^'"]{0,32}(?:token|auth|secret|password)|\bnavigator\s*\.\s*sendBeacon\s*\(|<(?:iframe|object|embed|base)\b|\b(?:formaction|action)\s*=\s*['"]?\s*(?:https?:)?//|\bdata:\s*(?:text/(?:html|javascript)|application/(?:javascript|xhtml\+xml))|<input\b[^>]*\btype\s*=\s*['"]?password\b""", re.I)
    if unsafe.search(normalized):
        raise Stop('В HTML есть обращение к сессии, активная вставка или форма передачи данных. Публикация отменена.')
