lines = open('D:/code/aryan/DEN/index.html','r',encoding='utf-8').readlines()
for i,l in enumerate(lines):
    if i == 303:
        print('BEFORE:', repr(l))
        # replace d.backend||"http") part and the bullet; keep only friendly type
        lines[i] = '    el.innerHTML=`<div class="info"><div class="n">${escapeHtml(d.name||d.dev_id||d.host)}</div><div class="t">${escapeHtml(d.type||"Smart device")}</div></div><button class="small primary" onclick="addDiscovered(${JSON.stringify(d).replace(/\\x27/g,"\\\\\\x27")})">Add</button>`;\n'
        print('AFTER :', repr(lines[i]))
        break
open('D:/code/aryan/DEN/index.html','w',encoding='utf-8').writelines(lines)
print('done')
