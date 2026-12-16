/** @file Load application behaviour scenarios in Bun. */
import {plugin} from 'bun';
import {bunTestCucumber, loadFeatures} from './cucumber.js';

await plugin(bunTestCucumber({stepDefinitionsPattern: 'tests/**/*.steps.ts'}));
await loadFeatures('features/**/*.feature');
