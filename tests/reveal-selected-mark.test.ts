/** @file Verify horizontal reveal scroll math and DOM behaviour when the inspector obscures a selected mark. */
import {describe, expect, it} from 'bun:test';
import {renderHook} from '@testing-library/react';
import {
  applyRevealScroll,
  createPendingRevealState,
  computeRevealScrollLeft,
  measureRevealScrollGeometry,
  prefersReducedMotion,
  REVEAL_LEFT_MARGIN_PX,
  REVEAL_RIGHT_MARGIN_PX,
  useRevealSelectedMark,
  type RevealScrollGeometry
} from '../src/ui/reveal-selected-mark';

/** Build a minimal DOM box mock for selected-mark reveal tests. */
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

describe('computeRevealScrollLeft', () => {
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
      name: 'reduces left margin when the mark nearly fills the available span',
      geometry: {...baseline, clientWidth: 320, containerRight: 320, scrollLeft: 300, markLeft: 180, markRight: 304},
      expected: 284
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

  it('keeps the right margin while a later bank sticky cell moves across the pane', () => {
    const movingBank = {
      ...baseline,
      scrollLeft: 357,
      scrollWidth: 3093,
      clientWidth: 896,
      containerRight: 896,
      markLeft: 868.28,
      markRight: 896.28,
      stickyLeft: 672.59,
      stickyRight: 864.59
    };
    expect(computeRevealScrollLeft(movingBank)).toBe(389);

    const pinnedBank = {...movingBank, stickyLeft: 0, stickyRight: 192, markLeft: 140, markRight: 160};
    expect(computeRevealScrollLeft(pinnedBank)).toBe(293);
  });
});

it('keeps a moving bank mark clear when the narrow pane pins its repository cell', () => {
  const narrowBank = {
    ...baseline,
    scrollWidth: 1000,
    clientWidth: 240,
    containerRight: 240,
    stickyLeft: 5,
    stickyRight: 197,
    markLeft: 217,
    markRight: 245
  };
  const target = computeRevealScrollLeft(narrowBank);
  expect(target).toBe(13);
  const finalMarkLeft = narrowBank.markLeft - (target ?? 0);
  const pinnedRight = narrowBank.containerLeft + (narrowBank.stickyRight - narrowBank.stickyLeft);
  expect(finalMarkLeft).toBeGreaterThanOrEqual(pinnedRight + REVEAL_LEFT_MARGIN_PX);
});

it('reveals the whole mark when a 230px pane cannot preserve the moving-cell margin', () => {
  // With stickyLeft > 1, visibleLeft must stay at containerLeft (0) rather than
  // stickyRight (212); otherwise stickyClearance clips the reveal to 20px.
  const movingBank = {
    ...baseline,
    scrollWidth: 1000,
    clientWidth: 230,
    containerRight: 230,
    stickyLeft: 20,
    stickyRight: 212,
    markLeft: 232,
    markRight: 260
  };
  const target = computeRevealScrollLeft(movingBank);
  expect(target).toBe(30);
  expect(movingBank.markRight - (target ?? 0)).toBeLessThanOrEqual(movingBank.containerRight);

  const pinnedBank = {...movingBank, stickyLeft: 0, stickyRight: 192};
  expect(computeRevealScrollLeft(pinnedBank)).toBe(30);
});

it('measures stickyLeft for a moving bank cell before computing the reveal scroll', () => {
  const fixture = makeRevealDom(896, 896, 3093);
  fixture.container.scrollLeft = 357;
  const sticky = fixture.container.querySelector('.repository-name');
  if (!(sticky instanceof HTMLElement)) throw new Error('Expected repository-name sticky cell');
  sticky.getBoundingClientRect = () => makeRect(672.59, 864.59);
  fixture.mark.getBoundingClientRect = () => makeRect(868.28, 896.28);

  const geometry = measureRevealScrollGeometry(fixture.container, fixture.mark);
  expect(geometry.stickyLeft).toBe(672.59);
  expect(computeRevealScrollLeft(geometry)).toBe(389);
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
function makeRevealDom(clientWidth = 800, outerRight = 800, scrollWidth = 1400) {
  const calls: RecordedScrollCall[] = [];
  const pending = createPendingRevealState();
  const container = document.createElement('section');
  Object.defineProperties(container, {
    scrollLeft: {value: 0, writable: true},
    scrollWidth: {value: scrollWidth},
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
  return {container, mark, calls, pending};
}

/** Bind one test mark and scroll pane to the hook's board references. */
function hookRefs(fixture: ReturnType<typeof makeRevealDom>, sessionId = 'root') {
  return {
    boardScrollRef: {current: fixture.container},
    markNodesRef: {current: new Map([[sessionId, fixture.mark]])}
  };
}

/** Compose geometry, policy and effect for one explicitly owned test fixture. */
function reveal(fixture: ReturnType<typeof makeRevealDom>, isReducedMotion: boolean): boolean {
  const target = computeRevealScrollLeft(measureRevealScrollGeometry(fixture.container, fixture.mark));
  return applyRevealScroll(fixture.container, target, isReducedMotion, fixture.pending);
}

/** Assert the selected mark issues one scroll to a given offset and behaviour. */
function expectReveal(fixture: ReturnType<typeof makeRevealDom>, left: number, scrollBehaviour: ScrollBehavior): void {
  expect(reveal(fixture, scrollBehaviour === 'auto')).toBe(true);
  expect(fixture.calls.at(-1)).toEqual({left, scrollBehaviour});
}

/** Begin one smooth right reveal before testing a replacement selection. */
function makePendingReveal() {
  const fixture = makeRevealDom();
  expectReveal(fixture, 50 + REVEAL_RIGHT_MARGIN_PX, 'smooth');
  return fixture;
}

describe('selected-mark reveal effect', () => {
  it('applies automatic scrolling for reduced motion', () => {
    const fixture = makePendingReveal();
    expectReveal(fixture, 50 + REVEAL_RIGHT_MARGIN_PX, 'auto');
  });

  it.each([
    {matches: true, behaviour: 'auto'},
    {matches: false, behaviour: 'smooth'}
  ] as const)('reads the media preference when reduced motion is $matches', ({matches, behaviour}) => {
    const previous = Object.getOwnPropertyDescriptor(globalThis, 'matchMedia');
    Object.defineProperty(globalThis, 'matchMedia', {
      configurable: true,
      value: (query: string) => ({media: query, matches})
    });
    try {
      const fixture = makeRevealDom();
      const refs = hookRefs(fixture);
      renderHook(() => useRevealSelectedMark(refs, 'root', true, prefersReducedMotion));
      expect(fixture.calls.at(-1)?.scrollBehaviour).toBe(behaviour);
    } finally {
      if (previous) Object.defineProperty(globalThis, 'matchMedia', previous);
      else Reflect.deleteProperty(globalThis, 'matchMedia');
    }
  });

  it('reveals a mark clipped by a reserved vertical scrollbar and adds right margin', () => {
    const fixture = makeRevealDom(784, 800);
    fixture.mark.getBoundingClientRect = () => makeRect(776, 790);
    expectReveal(fixture, 6 + REVEAL_RIGHT_MARGIN_PX, 'smooth');
  });

  it('retargets an earlier smooth reveal when a new selected mark is already visible', () => {
    const fixture = makePendingReveal();
    fixture.container.scrollLeft = 250;
    fixture.mark.getBoundingClientRect = () => makeRect(220, 240);
    reveal(fixture, false);
    expect(fixture.calls).toHaveLength(2);
    expect(fixture.calls[1]).toEqual({left: 250, scrollBehaviour: 'auto'});
  });

  it('retargets a new selection hidden behind the sticky repository column', () => {
    const fixture = makePendingReveal();
    fixture.container.scrollLeft = 250;
    fixture.mark.getBoundingClientRect = () => makeRect(150, 170);
    expectReveal(fixture, 250 - (192 - 150 + REVEAL_LEFT_MARGIN_PX), 'smooth');
    expect(fixture.calls).toHaveLength(2);
  });
});

describe('useRevealSelectedMark guards', () => {
  it('uses the explicitly supplied reduced-motion flag', () => {
    const fixture = makeRevealDom();
    const refs = hookRefs(fixture);
    const calls: string[] = [];
    const readReducedMotion = (): boolean => {
      calls.push('preference');
      return true;
    };
    renderHook(() => useRevealSelectedMark(refs, 'root', true, readReducedMotion));
    expect(calls).toEqual(['preference']);
    expect(fixture.calls.at(-1)?.scrollBehaviour).toBe('auto');
  });

  it('does not let a second hook cancel the first hook’s smooth reveal on a shared pane', () => {
    const fixture = makeRevealDom();
    const firstRefs = hookRefs(fixture, 'first');
    const first = renderHook(() => useRevealSelectedMark(firstRefs, 'first', true, () => false));
    const firstCalls: RecordedScrollCall[] = [{left: 50 + REVEAL_RIGHT_MARGIN_PX, scrollBehaviour: 'smooth'}];
    expect(fixture.calls).toEqual(firstCalls);

    fixture.mark.getBoundingClientRect = () => makeRect(220, 240);
    const secondRefs = hookRefs(fixture, 'second');
    const second = renderHook(() => useRevealSelectedMark(secondRefs, 'second', true, () => false));
    expect(fixture.calls).toEqual(firstCalls);
    second.unmount();
    first.unmount();
  });

  it.each([
    {name: 'closed inspector', isOpen: false, selectedId: 'root', hasContainer: true, hasMark: true},
    {name: 'no selection', isOpen: true, selectedId: null, hasContainer: true, hasMark: true},
    {name: 'missing container', isOpen: true, selectedId: 'root', hasContainer: false, hasMark: true},
    {name: 'missing mark', isOpen: true, selectedId: 'root', hasContainer: true, hasMark: false}
  ])('does not scroll with $name', ({isOpen, selectedId, hasContainer, hasMark}) => {
    const fixture = makeRevealDom();
    const boardScrollRef = {current: hasContainer ? fixture.container : null};
    const markNodesRef = {current: new Map(hasMark ? [['root', fixture.mark]] : [])};
    renderHook(() => useRevealSelectedMark({boardScrollRef, markNodesRef}, selectedId, isOpen, () => false));
    expect(fixture.calls).toHaveLength(0);
  });
});
