/** @file Own the synthetic roadmaps for Demo, apart from the calculations that read them. */
import examples from './examples.json';
import type {Link} from './model';

export const samples = new Map(Object.entries(examples));

/** Read the bundled session links of one sample.
 * @param name Fixture key, for example leynos/mapsplice.
 * @returns Links by task anchor, or undefined for any other repository.
 */
export function sampleLinks(name: string): Map<string, Link> | undefined {
  const example = samples.get(name);
  return example && new Map<string, Link>(Object.entries(example.sessionsByAnchor));
}
