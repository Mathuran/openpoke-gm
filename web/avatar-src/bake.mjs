// Bake the avatar's sprite sheets: node web/avatar-src/bake.mjs
//
// Renders animations.json through rig.js (three.js, headless Chromium) into one single-row WebP strip
// per state in web/public/avatar/, plus manifest.json for the player. Costs nothing and needs no
// network; takes about 15 s on software GL. Re-run it only when the character or its animations change,
// then commit the sheets.
//
// Needs Playwright with Chromium, which is not an app dependency: it resolves from NODE_PATH or a
// global install (the cloud environment has one). Otherwise: npm i --no-save playwright && npx playwright install chromium
import { createRequire } from 'node:module';
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const outDir = join(here, '..', 'public', 'avatar');
const require = createRequire(import.meta.url);

let chromium;
try {
  ({ chromium } = require('playwright'));
} catch {
  console.error('Playwright was not found. See the note at the top of web/avatar-src/bake.mjs.');
  process.exit(1);
}

const animations = JSON.parse(readFileSync(join(here, 'animations.json'), 'utf8'));
const browser = await chromium.launch({
  args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'],
});
const failures = [];
try {
  const page = await browser.newPage();
  page.on('pageerror', (e) => failures.push(String(e)));
  await page.setContent('<!doctype html><meta charset="utf-8"><body></body>');
  await page.addScriptTag({ path: join(here, 'vendor', 'three.min.js') });
  await page.addScriptTag({ path: join(here, 'rig.js') });

  const baked = await page.evaluate(async (animations) => {
    const R = window.AvatarRig;
    const { spec, warnings } = R.normalizeSpec(animations, animations);
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
    renderer.setPixelRatio(1);
    renderer.setSize(R.RS, R.RS, false);
    renderer.setClearColor(0x000000, 0);
    renderer.outputEncoding = THREE.sRGBEncoding;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.0;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    const rig = R.buildRig(renderer);
    const states = {};
    for (const state of R.STATES) {
      const S = spec[state];
      const frames = Math.round(S.seconds * R.FPS);
      const strip = document.createElement('canvas');
      strip.width = frames * R.FRAME;
      strip.height = R.FRAME;
      const g = strip.getContext('2d');
      g.imageSmoothingQuality = 'high';
      for (let i = 0; i < frames; i++) {
        const t = i / frames;
        R.applyPose(rig, R.sampleKeys(S.keys, t), state, t);
        renderer.render(rig.scene, rig.cam);
        g.drawImage(renderer.domElement, i * R.FRAME, 0, R.FRAME, R.FRAME);
      }
      const blob = await new Promise((resolve) => strip.toBlob(resolve, 'image/webp', 0.88));
      const data = await new Promise((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(',')[1]);
        reader.readAsDataURL(blob);
      });
      states[state] = {
        frames,
        seconds: S.seconds,
        poster: Math.round(S.poster * frames) % frames,
        type: blob.type,
        data,
      };
    }
    renderer.dispose();
    try {
      renderer.forceContextLoss(); // the app never holds a WebGL context; neither does this page after baking
    } catch {}
    return { fps: R.FPS, frame: R.FRAME, states, warnings };
  }, animations);

  if (failures.length) throw new Error(failures.join('\n'));
  mkdirSync(outDir, { recursive: true });
  const manifest = { frame: baked.frame, fps: baked.fps, states: {} };
  let total = 0;
  for (const [state, s] of Object.entries(baked.states)) {
    if (s.type !== 'image/webp') throw new Error(`${state}: this Chromium cannot encode WebP (got ${s.type})`);
    const bytes = Buffer.from(s.data, 'base64');
    writeFileSync(join(outDir, `${state}.webp`), bytes);
    manifest.states[state] = { frames: s.frames, seconds: s.seconds, poster: s.poster };
    total += bytes.length;
  }
  writeFileSync(join(outDir, 'manifest.json'), JSON.stringify(manifest, null, 2) + '\n');
  for (const w of baked.warnings) console.warn('warning:', w);
  console.log(`baked ${Object.keys(baked.states).length} sheets, ${(total / 1024).toFixed(0)} KB, into ${outDir}`);
} finally {
  await browser.close();
}
