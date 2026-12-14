/**
 * @file Rebalance panorama repositories into up to PANORAMA_COLUMN_LIMIT
 * contiguous columns by their rendered tile-row height.
 *
 * repositoryTileRows measures one repository row. rebalancePanoramaBanks
 * partitions sorted repositories. The cycle with board-model.ts is intentional:
 * this module imports countStage and WORKFLOW_STAGES, while board-model's
 * createBanks calls rebalancePanoramaBanks after both modules initialize.
 */
import {countStage, type RepositorySessions, WORKFLOW_STAGES} from './board-model';

/** Maximum side-by-side columns rendered in panorama presentation. */
export const PANORAMA_COLUMN_LIMIT = 3;

/** Target ceiling of tile rows per panorama column before columns grow. */
export const PANORAMA_TARGET_TILE_ROWS = 35;

/** Fixed number of task marks wrapped across each stage cell row. */
export const MARKS_PER_TILE_ROW = 5;

interface PartitionScore {
  readonly peak: number;
  readonly spread: number;
}

interface FirstCutCandidate {
  readonly first: number;
  readonly score: PartitionScore;
}

/**
 * Count the rendered vertical height in rows of tiles for one repository row.
 * Each workflow stage wraps five marks across with at least one row.
 * @param repository Grouped workflow sessions belonging to one repository.
 * @returns Rendered tile-row height (at least 1).
 * @example
 * repositoryTileRows({name: 'leynos/ishiban', sessions: sixPlanningSessions}); // 2
 */
export function repositoryTileRows(repository: RepositorySessions): number {
  let maxRows = 1;
  for (const stage of WORKFLOW_STAGES) {
    const stageRows = Math.ceil(countStage(repository.sessions, stage) / MARKS_PER_TILE_ROW);
    if (stageRows > maxRows) {
      maxRows = stageRows;
    }
  }
  return maxRows;
}

/** Compute cumulative tile-row sums so any slice weight is O(1). */
function prefixSums(weights: readonly number[]): number[] {
  const sums = [0];
  let running = 0;
  for (const weight of weights) {
    running += weight;
    sums.push(running);
  }
  return sums;
}

/** Count the minimum sequential columns required to stay within a tile-row cap. */
function neededColumnsForCap(weights: readonly number[], maxTileRows: number): number {
  let columns = 1;
  let current = 0;
  for (const weight of weights) {
    if (weight > maxTileRows) {
      return Number.POSITIVE_INFINITY;
    }
    if (current + weight > maxTileRows) {
      columns += 1;
      current = weight;
    } else {
      current += weight;
    }
  }
  return columns;
}

/** Compare two candidate partitions by peak column height, then sum of squares. */
function isBetterScore(candidate: PartitionScore, best: PartitionScore): boolean {
  if (candidate.peak !== best.peak) {
    return candidate.peak < best.peak;
  }
  return candidate.spread < best.spread;
}

/** Find the optimal split index for two contiguous columns in O(n). */
function splitTwo(sums: readonly number[]): number {
  const total = sums.at(-1) ?? 0;
  let bestCut = 1;
  let bestScore: PartitionScore = {peak: Number.POSITIVE_INFINITY, spread: Number.POSITIVE_INFINITY};
  for (let cut = 1; cut < sums.length - 1; cut += 1) {
    const left = sums[cut] ?? 0;
    const right = total - left;
    const score: PartitionScore = {peak: Math.max(left, right), spread: left * left + right * right};
    if (isBetterScore(score, bestScore)) {
      bestScore = score;
      bestCut = cut;
    }
  }
  return bestCut;
}

/** Score one three-column partition defined by prefix sum indices firstCut and secondCut. */
function scoreThreeCut(sums: readonly number[], firstCut: number, secondCut: number, total: number): PartitionScore {
  const first = sums[firstCut] ?? 0;
  const firstTwo = sums[secondCut] ?? 0;
  const second = firstTwo - first;
  const third = total - firstTwo;
  return {
    peak: Math.max(first, second, third),
    spread: first * first + second * second + third * third
  };
}

/** Advance the monotonic midpoint cut for the prefix ending at secondCut. */
function advanceMidpoint(sums: readonly number[], currentMid: number, secondCut: number): number {
  const firstTwo = sums[secondCut] ?? 0;
  let mid = currentMid;
  while (mid + 1 < secondCut) {
    const nextSum = sums[mid + 1] ?? 0;
    if (nextSum * 2 > firstTwo) break;
    mid += 1;
  }
  return mid;
}

/** Pick the better of the two midpoint candidates for one fixed second cut. */
function bestFirstCut(sums: readonly number[], mid: number, second: number, total: number): FirstCutCandidate {
  const leftScore = scoreThreeCut(sums, mid, second, total);
  if (mid + 1 >= second) {
    return {first: mid, score: leftScore};
  }
  const rightScore = scoreThreeCut(sums, mid + 1, second, total);
  return isBetterScore(rightScore, leftScore) ? {first: mid + 1, score: rightScore} : {first: mid, score: leftScore};
}

/** Find the optimal pair of split indices for three contiguous columns in O(n). */
function splitThree(sums: readonly number[]): readonly [number, number] {
  const total = sums.at(-1) ?? 0;
  const count = sums.length - 1;
  let bestFirst = 1;
  let bestSecond = 2;
  let bestScore: PartitionScore = {peak: Number.POSITIVE_INFINITY, spread: Number.POSITIVE_INFINITY};
  let mid = 1;

  for (let second = 2; second < count; second += 1) {
    mid = advanceMidpoint(sums, mid, second);
    const candidate = bestFirstCut(sums, mid, second, total);
    if (isBetterScore(candidate.score, bestScore)) {
      bestScore = candidate.score;
      bestFirst = candidate.first;
      bestSecond = second;
    }
  }
  return [bestFirst, bestSecond];
}

/**
 * Partition sorted repositories across up to three panorama columns by tile rows.
 * Keeps every column at or below targetTileRows whenever feasible across three
 * columns, growing column heights only when that cap cannot be satisfied.
 * @param repositories Sorted repository groups to lay out in order.
 * @param targetTileRows Desired maximum rows of tiles per column (default 35).
 * @returns One to three non-empty contiguous repository banks (or [[]] when empty).
 * @example
 * rebalancePanoramaBanks(repositories); // <= 3 banks, each <= 35 tile rows when feasible
 */
export function rebalancePanoramaBanks(
  repositories: readonly RepositorySessions[],
  targetTileRows: number = PANORAMA_TARGET_TILE_ROWS
): RepositorySessions[][] {
  if (repositories.length === 0) {
    return [[]];
  }
  const weights = repositories.map((repository) => repositoryTileRows(repository));
  const needed = neededColumnsForCap(weights, targetTileRows);
  const columnCount = needed <= PANORAMA_COLUMN_LIMIT ? needed : Math.min(PANORAMA_COLUMN_LIMIT, repositories.length);
  if (columnCount <= 1) {
    return [[...repositories]];
  }
  const sums = prefixSums(weights);
  if (columnCount === 2) {
    const cut = splitTwo(sums);
    return [repositories.slice(0, cut), repositories.slice(cut)];
  }
  const [firstCut, secondCut] = splitThree(sums);
  return [repositories.slice(0, firstCut), repositories.slice(firstCut, secondCut), repositories.slice(secondCut)];
}
