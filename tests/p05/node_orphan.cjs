// O Job externo precisa recolher este descendente mesmo na saída com erro.
const fs = require('node:fs');
const path = require('node:path');
const child = require('node:child_process').spawn(
  process.execPath, ['-e', 'setTimeout(() => {}, 30000)'],
  // Evita a limpeza automática pelo Node ao sair. O Job do verificador
  // continua contendo a árvore inteira, sem abrir janela.
  { stdio: 'inherit', windowsHide: true, detached: true }
);
fs.writeFileSync(path.join(process.argv[2], 'child.txt'), String(child.pid));
setInterval(() => {
  if (fs.existsSync(path.join(process.argv[2], 'exit.txt'))) process.exit(7);
}, 20);
setTimeout(() => process.exit(9), 10000);
