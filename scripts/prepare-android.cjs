// Generate an isolated, unsigned Android workspace from the tracked sources.
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const source = path.resolve(__dirname, '..');
const destination = path.resolve(process.argv[2] || path.join(source, '.build', 'android-workspace'));
const npm = process.platform === 'win32' ? 'npm.cmd' : 'npm';
const overlays = [
  'android/app/build.gradle',
  'android/app/src/main/AndroidManifest.xml',
  'android/app/src/main/java/app/playrush/game/MainActivity.java',
  'android/app/src/main/java/app/playrush/game/RankedPrivacy.java',
  'android/app/src/main/java/app/playrush/game/PracticeStorage.java',
];

function run(command, args, options = {}) {
  const result = spawnSync(command, args, { cwd:destination, stdio:'inherit', ...options });
  if (result.error || result.status !== 0) {
    throw new Error(`Command failed: ${command} ${args.join(' ')}`, { cause:result.error });
  }
}
function copy(relative) {
  const out = path.join(destination, relative);
  fs.mkdirSync(path.dirname(out), { recursive:true });
  fs.copyFileSync(path.join(source, relative), out);
}
try {
  if (fs.existsSync(destination)) throw new Error('Choose a new destination; existing workspaces are not overwritten.');
  for(const file of overlays) {
    if (!fs.existsSync(path.join(source,file))) throw new Error(`Missing Android overlay: ${file}`);
  }
  fs.mkdirSync(destination, { recursive:true });
  for(const file of ['package.json','package-lock.json','capacitor.config.json']) copy(file);
  fs.cpSync(path.join(source,'FrontEnd'), path.join(destination,'FrontEnd'), { recursive:true });
  run(npm, ['ci','--no-audit','--no-fund'], { shell:process.platform === 'win32' });
  const cap = path.join(destination,'node_modules','@capacitor','cli','bin','capacitor');
  run(process.execPath,[cap,'add','android']);
  for(const file of overlays) copy(file);
  run(process.execPath,[cap,'sync','android']);
  console.log(`Android Studio project: ${path.join(destination,'android')}`);
} catch (error) {
  console.error(error.message);
  process.exitCode=1;
}
