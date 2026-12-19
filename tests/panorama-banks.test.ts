/** @file Verify tile-row-based three-column panorama rebalancing and optimality properties. */
import {describe, expect, it} from 'bun:test';
import fc from 'fast-check';
import type {Session} from '../src/contracts';
import type {SessionFamily} from '../src/session-families';
import {createBanks, type RepositorySessions, WORKFLOW_STAGES} from '../src/ui/board-model';
import {
  PANORAMA_COLUMN_LIMIT,
  PANORAMA_TARGET_TILE_ROWS,
  rebalancePanoramaBanks,
  repositoryTileRows
} from '../src/ui/panorama-banks';
import {createBoardSnapshot, firstSession} from './board-fixtures';

const BASE_SESSION: Session = {...firstSession(createBoardSnapshot()), latestTurn: null, source: 'persisted'};

/** Build one repository fixture whose tallest workflow stage occupies the requested tile rows. */
function repoWithTileRows(name: string, tileRows: number, stage: Session['stage'] = 'merged'): RepositorySessions {
  const sessionCount = Math.max(1, (tileRows - 1) * 5 + 1);
  return repoWithStageCounts(name, {[stage]: sessionCount});
}

/** Build one row with independently counted marks in several workflow stages. */
function repoWithStageCounts(name: string, counts: Partial<Record<Session['stage'], number>>): RepositorySessions {
  const sessions: SessionFamily[] = WORKFLOW_STAGES.flatMap((stage) =>
    Array.from({length: counts[stage] ?? 0}, (_, index) => {
      const member: Session = {
        ...BASE_SESSION,
        sessionId: `${name}-${stage}-${index}`,
        repoFullName: name,
        stage
      };
      return {
        rootId: member.sessionId,
        context: member,
        activity: member,
        members: [member],
        recencyIncomplete: false,
        recencyBudgetLimited: false
      };
    })
  );
  return {name, sessions};
}

/** Sum the rendered tile rows inside one bank. */
function bankTileRows(bank: readonly RepositorySessions[]): number {
  let total = 0;
  for (const repo of bank) {
    total += repositoryTileRows(repo);
  }
  return total;
}

/** Sum one contiguous slice of tile-row weights. */
function sliceTotal(weights: readonly number[], start: number, end: number): number {
  return weights.slice(start, end).reduce((acc, value) => acc + value, 0);
}

/** Compute the brute-force minimum possible peak column height across up to 3 contiguous columns. */
function bruteForceOptimalPeak(weights: readonly number[]): number {
  let best = sliceTotal(weights, 0, weights.length);
  for (let firstCut = 1; firstCut < weights.length; firstCut += 1) {
    const left = sliceTotal(weights, 0, firstCut);
    best = Math.min(best, Math.max(left, sliceTotal(weights, firstCut, weights.length)));
    for (let secondCut = firstCut + 1; secondCut < weights.length; secondCut += 1) {
      const middle = sliceTotal(weights, firstCut, secondCut);
      const right = sliceTotal(weights, secondCut, weights.length);
      best = Math.min(best, Math.max(left, middle, right));
    }
  }
  return best;
}

it('breaks equal-peak three-bank ties by the smaller squared-height sum', () => {
  const repositories = [1, 1, 2, 4].map((rows, index) => repoWithTileRows(`org/tie-${index}`, rows));
  const banks = rebalancePanoramaBanks(repositories, 3);
  expect(banks.map((bank) => bankTileRows(bank))).toEqual([2, 2, 4]);

  const tieBreaker = [4, 1, 1, 2].map((rows, index) => repoWithTileRows(`org/balanced-tie-${index}`, rows));
  const balancedBanks = rebalancePanoramaBanks(tieBreaker, 3);
  expect(balancedBanks.map((bank) => bankTileRows(bank))).toEqual([4, 2, 2]);
});

it('rebalances more than 30 repositories and empty lists through createBanks in panorama mode', () => {
  const repos = Array.from({length: 36}, (_, idx) => repoWithTileRows(`org/pano-${idx}`, 2));
  const panoramaBanks = createBanks(repos, 'panorama');
  expect(panoramaBanks).toHaveLength(3);
  expect(panoramaBanks.flatMap((bank) => bank.map((repo) => repo.name))).toEqual(repos.map((repo) => repo.name));
  expect(createBanks([], 'panorama')).toEqual([[]]);
});

describe('panorama tile-row rebalancing', () => {
  it('keeps an empty repository list as one empty bank', () => {
    expect(rebalancePanoramaBanks([])).toEqual([[]]);
  });

  it('measures each repository by its tallest workflow stage in five-mark rows', () => {
    const repo = repoWithTileRows('leynos/ishiban', 4, 'building');
    expect(repositoryTileRows(repo)).toBe(4);
    expect(repositoryTileRows(repoWithTileRows('leynos/small', 1, 'planning'))).toBe(1);
    expect(repositoryTileRows(repoWithStageCounts('org/mixed', {planning: 11, building: 6}))).toBe(3);
    expect(repositoryTileRows({name: 'org/empty', sessions: []})).toBe(1);
  });

  it('keeps columns at or below 35 tile rows when feasible across 1, 2, or 3 columns', () => {
    const single = Array.from({length: 7}, (_, idx) => repoWithTileRows(`org/one-${idx}`, 5));
    const singleBanks = rebalancePanoramaBanks(single);
    expect(singleBanks).toHaveLength(1);
    expect(bankTileRows(singleBanks[0] ?? [])).toBe(35);

    const two = Array.from({length: 10}, (_, idx) => repoWithTileRows(`org/two-${idx}`, 6));
    const twoBanks = rebalancePanoramaBanks(two);
    expect(twoBanks).toHaveLength(2);
    expect(twoBanks.map((bank) => bankTileRows(bank))).toEqual([30, 30]);

    const three = Array.from({length: 15}, (_, idx) => repoWithTileRows(`org/three-${idx}`, 7));
    const threeBanks = rebalancePanoramaBanks(three);
    expect(threeBanks).toHaveLength(3);
    expect(threeBanks.map((bank) => bankTileRows(bank))).toEqual([35, 35, 35]);
  });

  it('grows columns past 35 tile rows only when fitting inside three columns is impossible', () => {
    const heavy = Array.from({length: 12}, (_, idx) => repoWithTileRows(`org/heavy-${idx}`, 12));
    const banks = rebalancePanoramaBanks(heavy);
    expect(banks).toHaveLength(PANORAMA_COLUMN_LIMIT);
    expect(banks.map((bank) => bankTileRows(bank))).toEqual([48, 48, 48]);

    const singleGiant = [
      repoWithTileRows('org/a-giant', 42),
      repoWithTileRows('org/b-small', 8),
      repoWithTileRows('org/c-small', 8)
    ];
    const giantBanks = rebalancePanoramaBanks(singleGiant);
    expect(giantBanks).toHaveLength(3);
    expect(giantBanks.map((bank) => bankTileRows(bank))).toEqual([42, 8, 8]);
  });

  it('preserves continuous single-bank layout in matrix presentation', () => {
    const repos = Array.from({length: 40}, (_, idx) => repoWithTileRows(`org/repo-${idx}`, 2));
    const matrixBanks = createBanks(repos, 'matrix');
    expect(matrixBanks).toHaveLength(1);
    expect(matrixBanks[0]).toHaveLength(40);
  });

  it('matches the brute-force minimum peak height and preserves repository order for arbitrary weights', () => {
    const weightsArbitrary = fc.array(fc.integer({min: 1, max: 45}), {minLength: 1, maxLength: 18});
    fc.assert(
      fc.property(weightsArbitrary, (weights) => {
        const repos = weights.map((weight, idx) => repoWithTileRows(`org/r-${String(idx).padStart(2, '0')}`, weight));
        const banks = rebalancePanoramaBanks(repos);
        const flattened = banks.flatMap((bank) => bank.map((repo) => repo.name));
        expect(flattened).toEqual(repos.map((repo) => repo.name));
        expect(banks.length).toBeGreaterThanOrEqual(1);
        expect(banks.length).toBeLessThanOrEqual(PANORAMA_COLUMN_LIMIT);

        const heights = banks.map((bank) => bankTileRows(bank));
        const actualPeak = Math.max(...heights);
        const optimalPeak = bruteForceOptimalPeak(weights);
        if (optimalPeak <= PANORAMA_TARGET_TILE_ROWS) {
          expect(actualPeak).toBeLessThanOrEqual(PANORAMA_TARGET_TILE_ROWS);
        } else {
          expect(actualPeak).toBe(optimalPeak);
        }
      })
    );
  });
});
