/** @file Declare the subset of the Bun Cucumber plugin used by Studio. */
import type {BunPlugin} from 'bun';
type Register<T> = (pattern: string, step: (state: T) => T | Promise<T>) => void;
export function bunTestCucumber(options: {stepDefinitionsPattern: string}): BunPlugin;
export function loadFeatures(pattern: string): Promise<void>;
export function withState<T>(): Record<'Given' | 'When' | 'Then', Register<T>>;
