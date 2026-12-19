/**
 * @file Build the production browser bundle into the packaged `ishiban/web`
 * directory.
 *
 * The directory is recreated on every run so a stale asset can never survive a
 * rename in the source tree, and the seven files written here are exactly the
 * ones `pyproject.toml` ships in the wheel and the sdist. `rmSync` and
 * `copyFileSync` keep the clean and copy steps portable to Windows, where a
 * shell `rm`/`cp` would not exist.
 */
import {copyFileSync, existsSync, readFileSync, rmSync, writeFileSync} from 'node:fs';

// The domain owns the assumed branch. Materialize that one Python constant for
// browser presentation before bundling so the labels follow classification.
const primaryPrSource = readFileSync('ishiban/primary_pr.py', 'utf8');
const branchAssignment = /^DEFAULT_BRANCH_FALLBACK = ("[^"\r\n]+")\r?$/mu.exec(primaryPrSource);
if (!branchAssignment?.[1]) {
  throw new Error('Cannot find the JSON-compatible DEFAULT_BRANCH_FALLBACK in ishiban/primary_pr.py');
}
const defaultBranchFallback = JSON.parse(branchAssignment[1]);
const generatedBranchPath = 'src/ui/primary-pr-branch.generated.json';
const generatedBranch = `${JSON.stringify({defaultBranchFallback}, null, 2)}\n`;
if (!existsSync(generatedBranchPath) || readFileSync(generatedBranchPath, 'utf8') !== generatedBranch) {
  writeFileSync(generatedBranchPath, generatedBranch);
}

const output = 'ishiban/web';
rmSync(output, {recursive: true, force: true});
await Bun.$`tailwindcss -i src/styles.css -o ${output}/styles.css --minify`;
await Bun.$`${process.execPath} build src/main.tsx --outdir ${output} --entry-naming app.js --minify`;
copyFileSync('src/index.html', `${output}/index.html`);
copyFileSync('src/favicon.ico', `${output}/favicon.ico`);
copyFileSync('src/favicon.png', `${output}/favicon.png`);
copyFileSync('src/coderabbit-rabbit.svg', `${output}/coderabbit-rabbit.svg`);
copyFileSync('src/coderabbit-rabbit-OFL.txt', `${output}/coderabbit-rabbit-OFL.txt`);
