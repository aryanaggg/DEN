lines = open('D:/code/aryan/DEN/index.html','r',encoding='utf-8').readlines()
for i,l in enumerate(lines):
    if l.strip().startswith('function escapeHtml'):
        print('FOUND at line', i+1, ':', repr(l))
        new = ('function escapeHtml(s){\n'
               '  var A=String.fromCharCode(38),L=String.fromCharCode(60),G=String.fromCharCode(62),Q=String.fromCharCode(34),S=String.fromCharCode(39);\n'
               '  return String(s).replace(/&/g,A+"amp;").replace(/</g,L+"lt;").replace(/>/g,G+"gt;").replace(/"/g,Q+"quot;").replace(/\'/g,S+"#39;");\n'
               '}\n')
        lines[i] = new
        break
open('D:/code/aryan/DEN/index.html','w',encoding='utf-8').writelines(lines)
print('done')
