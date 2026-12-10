/**
 * @file Build the production browser bundle into the packaged `ishiban/web`
 * directory.
 *
 * The directory is recreated on every run so a stale asset can never survive a
 * rename in the source tree, and the three files written here are exactly the
 * ones `pyproject.toml` ships in the wheel and the sdist. `rmSync` and
 * `copyFileSync` keep the clean and copy steps portable to Windows, where a
 * shell `rm`/`cp` would not exist.
 */
import {copyFileSync, rmSync} from 'node:fs';

const output = 'ishiban/web';
rmSync(output, {recursive: true, force: true});
await Bun.$`tailwindcss -i src/styles.css -o ${output}/styles.css --minify`;
await Bun.$`${process.execPath} build src/main.tsx --outdir ${output} --entry-naming app.js --minify`;
copyFileSync('src/index.html', `${output}/index.html`);
copyFileSync('src/favicon.ico', `${output}/favicon.ico`);
copyFileSync('src/favicon.png', `${output}/favicon.png`);
copyFileSync('src/coderabbit-rabbit.svg', `${output}/coderabbit-rabbit.svg`);
