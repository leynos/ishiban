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

/** Build real table ancestry with controlled scrollport and mark rectangles. */
function makeRevealDom(clientWidth = 800, outerRight = 800) {
  const calls: RecordedScrollCall[] = [];
  const container = document.createElement('section');
  Object.defineProperties(container, {
    scrollLeft: {value: 0, writable: true},
    scrollWidth: {value: 1400},
    clientWidth: {value: clientWidth}
  });
  container.getBoundingClientRect = () => makeRect(0, outerRight);
  container.scrollTo = makeScrollToSpy(calls);
  const row = document.createElement('tr');
  const sticky = document.createElement('th');
  sticky.className = 'repository-name';
  sticky.getBoundingClientRect = () => makeRect(0, 192);
  const cell = document.createElement('td');
  const mark = document.createElement('button');
  mark.getBoundingClientRect = () => makeRect(830, 850);
  cell.append(mark);
  row.append(sticky, cell);
  container.append(row);
  return {container, mark, calls};
}

/** Assert the selected mark issues one scroll to a given offset and behaviour. */
function expectReveal(fixture: ReturnType<typeof makeRevealDom>, left: number, scrollBehaviour: ScrollBehavior): void {
  expect(revealMarkInScrollContainer(fixture.container, fixture.mark, scrollBehaviour === 'auto')).toBe(true);
  expect(fixture.calls.at(-1)).toEqual({left, scrollBehaviour});
}

/** Begin one smooth right reveal before testing a replacement selection. */
function makePendingReveal() {
  const fixture = makeRevealDom();
  expectReveal(fixture, 50 + REVEAL_RIGHT_MARGIN_PX, 'smooth');
  return fixture;
}

describe('revealMarkInScrollContainer', () => {
  it('uses smooth scrolling normally and auto scrolling under prefers-reduced-motion', () => {
    const fixture = makePendingReveal();
    expectReveal(fixture, 50 + REVEAL_RIGHT_MARGIN_PX, 'auto');
  });

  it('reveals a mark clipped by a reserved vertical scrollbar and adds right margin', () => {
    const fixture = makeRevealDom(784, 800);
    fixture.mark.getBoundingClientRect = () => makeRect(776, 790);
    expectReveal(fixture, 6 + REVEAL_RIGHT_MARGIN_PX, 'smooth');
  });

  it('retargets an earlier smooth reveal when a new selected mark is already visible', () => {
    const fixture = makePendingReveal();
    fixture.mark.getBoundingClientRect = () => makeRect(220, 240);
    revealMarkInScrollContainer(fixture.container, fixture.mark, false);
    expect(fixture.calls).toHaveLength(2);
    expect(fixture.calls[1]).toEqual({left: 0, scrollBehaviour: 'auto'});
  });

  it('retargets a new selection hidden behind the sticky repository column', () => {
    const fixture = makePendingReveal();
    fixture.container.scrollLeft = 250;
    fixture.mark.getBoundingClientRect = () => makeRect(150, 170);
    expectReveal(fixture, 250 - (192 - 150 + REVEAL_LEFT_MARGIN_PX), 'smooth');
    expect(fixture.calls).toHaveLength(2);
  });
});
