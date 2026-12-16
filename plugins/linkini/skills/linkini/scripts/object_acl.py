"""Grant only READ to one just-uploaded object in the browser UI."""
import json,re,time
from static_check import check

def acl(c,name,step):
    check(re.fullmatch(r'linkini-view-[a-f0-9]{20}-[a-f0-9]{64}\.html',name),'Неверное имя HTML.')
    prefix="""const key="""+json.dumps(name)+""";
    if(location.origin+location.pathname!=="""+json.dumps(c.base)+"""||location.hash||[...new URL(location.href).searchParams.keys()].some(k=>k!=='versionsDisplay'))return false;
    const visible=e=>e.getBoundingClientRect().width>0;
    const unique=(s,match,root=document)=>{const a=[...root.querySelectorAll(s)].filter(e=>visible(e)&&match(e));return a.length===1?a[0]:null};
    const hit=e=>{if(!e||e.disabled)return false;e.click();return true};
    const exact=(s,v,root=document)=>unique(s,e=>e.innerText?.trim()===v,root);
    const row=unique('tr',r=>r.innerText.includes(key)&&[...r.querySelectorAll('a')].some(a=>a.innerText.trim()===key));
    const d=unique('[role=dialog]',e=>e.innerText.startsWith('Редактирование ACL')&&e.innerText.split('\\n')[1]===key);
    const lines=d?.innerText.split('\\n').slice(3).join('|');
    """
    actions={
    'row':"""const btn=row?.querySelectorAll('button');return btn?.length===2&&btn[0].getAttribute('data-qa')==='storage-object-copy'&&hit(btn[1])""",
    'menu':"""return !!row&&hit(unique('*',e=>!e.childElementCount&&e.innerText==='ACL объекта'))""",
    'focus':"""if(!d||lines!=='READ|Добавить|Сохранить|Отменить')return false;
        const input=d.querySelector('input');if(!input)return false;input.focus();return hit(input)""",
    'group':"""return !!d&&hit(exact('li','Публичные группы'))""",
    'all':"""return !!d&&hit(exact('span','All users'))""",
    'add':"""return !!d&&lines.includes('All users')&&lines.includes('READ')&&!/WRITE|CONTROL|authenticated/.test(lines)&&hit(exact('button','Добавить',d))""",
    'commit':"""return !!d&&lines==='READ|Добавить|Пользователь|Разрешения|All users|Публичная группа|New|READ|Отменить|Сохранить|Отменить'&&hit(exact('button[data-qa=submit-button]','Сохранить',d))"""
    }
    for _ in range(10):
        if c.js(prefix+actions[step])=='true':return
        time.sleep(.45)
    check(False,'Невозможно подтвердить READ для этого HTML. Проверьте форму ACL объекта. Этап '+step+'.')

def grant(c,name):
    for step in ('row','menu','focus','group','all','add','commit'):
        acl(c,name,step)
        time.sleep(.4)
    c.wait("return ![...document.querySelectorAll('[role=dialog]')].some(e=>e.innerText.startsWith('Редактирование ACL'))",20)
