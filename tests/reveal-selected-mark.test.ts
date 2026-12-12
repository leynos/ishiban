/** @file Verify horizontal reveal scroll math and DOM behaviour when the inspector obscures a selected mark. */
import {describe, expect, it} from 'bun:test';
import {
  computeRevealScrollLeft,
  REVEAL_LEFT_MARGIN_PX,
  REVEAL_RIGHT_MARGIN_PX,
  revealMarkInScrollContainer,
  type RevealScrollGeometry
} from '../src/ui/reveal-selected-mark';

/** Build a minimal DOM box mock for revealMarkInScrollContainer tests. */
function makeRect(left: number, right: number): DOMRect {
  return {
    left,
    right,
    top: 0,
    bottom: 20,
    width: right - left,
    height: 20,
    x: left,
    y: 0,
    toJSON: () => ({})
  };
}

describe('computeRevealScrollLeft', () => {
  const baseline: RevealScrollGeometry = {
    scrollLeft: 0,
    scrollWidth: 1400,
    clientWidth: 800,
    containerLeft: 0,
    containerRight: 800,
    markLeft: 820,
    markRight: 840,
    stickyRight: 192
  };
  const cases = [
    {
      name: 'scrolls right with breathing margin when the inspector clips the selected mark',
      geometry: baseline,
      expected: 40 + REVEAL_RIGHT_MARGIN_PX
    },
    {
      name: 'clamps to maxScrollLeft near the far right edge',
      geometry: {
        ...baseline,
        scrollLeft: 450,
        scrollWidth: 1200,
        clientWidth: 700,
        containerRight: 700,
        markLeft: 740,
        markRight: 760
      },
      expected: 500
    },
    {
      name: 'scrolls left when the mark is behind the sticky repository column',
      geometry: {...baseline, scrollLeft: 300, markLeft: 140, markRight: 160},
      expected: 300 - (192 - 140 + REVEAL_LEFT_MARGIN_PX)
    },
    {
      name: 'stays still when the mark is fully visible',
      geometry: {...baseline, scrollLeft: 100, markLeft: 250, markRight: 270},
      expected: null
    },
    {
      name: 'stays still when the container has no horizontal overflow',
      geometry: {...baseline, scrollWidth: 800},
      expected: null
    }
  ] satisfies readonly {name: string; geometry: RevealScrollGeometry; expected: number | null}[];

  it.each(cases)('$name', ({geometry, expected}) => {
    expect(computeRevealScrollLeft(geometry)).toBe(expected);
  });
});

interface RecordedScrollCall {
  readonly left: number | undefined;
  readonly scrollBehaviour: ScrollBehavior | undefined;
}

/** Build a DOM-compatible scrollTo spy that records options-object calls. */
function makeScrollToSpy(calls: RecordedScrollCall[]): HTMLElement['scrollTo'] {
  function scrollTo(options?: ScrollToOptions): void;
  function scrollTo(x: number, y: number): void;
  function scrollTo(optionsOrX?: ScrollToOptions | number): void {
    if (optionsOrX instanceof Object) {
      calls.push({left: optionsOrX.left, scrollBehaviour: optionsOrX.behavior});
    }
  }
  return scrollTo;
}

describe('revealMarkInScrollContainer', () => {
  it('uses smooth scrolling normally and auto scrolling under prefers-reduced-motion', () => {
    const calls: RecordedScrollCall[] = [];
    const container = document.createElement('section');
    Object.defineProperties(container, {
      scrollLeft: {value: 0, writable: true},
      scrollWidth: {value: 1400},
      clientWidth: {value: 800}
    });
    container.getBoundingClientRect = () => makeRect(0, 800);
    container.scrollTo = makeScrollToSpy(calls);

    const table = document.createElement('table');
    const row = document.createElement('tr');
    const sticky = document.createElement('th');
    sticky.className = 'repository-name';
    sticky.getBoundingClientRect = () => makeRect(0, 192);
    const cell = document.createElement('td');
    const mark = document.createElement('button');
    mark.getBoundingClientRect = () => makeRect(830, 850);
    cell.append(mark);
    row.append(sticky, cell);
    table.append(row);
    container.append(table);

    expect(revealMarkInScrollContainer(container, mark, false)).toBe(true);
    expect(calls.at(-1)).toEqual({left: 50 + REVEAL_RIGHT_MARGIN_PX, scrollBehaviour: 'smooth'});

    expect(revealMarkInScrollContainer(container, mark, true)).toBe(true);
    expect(calls.at(-1)).toEqual({left: 50 + REVEAL_RIGHT_MARGIN_PX, scrollBehaviour: 'auto'});
  });
});
