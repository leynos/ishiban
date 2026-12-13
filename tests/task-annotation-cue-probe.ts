/** @file Measure adjacent annotation cues inside real Chromium. */
import {Schema} from 'effect';

export const OverviewGeometrySchema = Schema.Struct({
  gap: Schema.Number,
  haloRight: Schema.Number,
  neighbourLeft: Schema.Number,
  sameRow: Schema.Boolean
});

export const OVERVIEW_HALO_PROBE = `(()=>{
  const marked=document.querySelector('button.session-mark[data-family-id="browser-task-1"]');
  const neighbour=document.querySelector('button.session-mark[data-family-id="browser-task-2"]');
  if(!marked||!neighbour)throw new Error('Missing adjacent task marks');
  const a=marked.getBoundingClientRect(),b=neighbour.getBoundingClientRect();
  const inset=parseFloat(getComputedStyle(marked,'::before').right);
  return {gap:b.left-a.right,haloRight:a.right-inset,neighbourLeft:b.left,sameRow:Math.abs(a.top-b.top)<1};
})()`;

export const AdjacentCuesSchema = Schema.Struct({
  sameRow: Schema.Boolean,
  gap: Schema.Number,
  dashed: Schema.Boolean,
  glowContained: Schema.Boolean,
  haloLeavesNeighbourClear: Schema.Boolean,
  haloBordersSeparated: Schema.Boolean,
  separated: Schema.Boolean,
  waiting: Schema.Boolean,
  pulse: Schema.Boolean,
  selected: Schema.Boolean,
  focused: Schema.Boolean,
  focusVisible: Schema.Boolean
});

export const ADJACENT_CUES_PROBE = `(()=>{
  const marks=['browser-task-1','browser-task-2','browser-task-3'].map(id=>
    document.querySelector('button.session-mark[data-family-id="'+id+'"]'));
  const [blocked,prioritized,waiting]=marks;
  if(!blocked||!prioritized||!waiting)throw new Error('Missing adjacent marks');
  const a=blocked.getBoundingClientRect(),b=prioritized.getBoundingClientRect();
  const sa=getComputedStyle(blocked),sb=getComputedStyle(prioritized);
  const ra=getComputedStyle(blocked,'::before'),rb=getComputedStyle(prioritized,'::before');
  const leftHaloRight=a.right-parseFloat(sa.borderRightWidth)-parseFloat(ra.right);
  const rightHaloLeft=b.left+parseFloat(sb.borderLeftWidth)+parseFloat(rb.left);
  const leftOutlineRight=a.right+parseFloat(sa.outlineOffset)+parseFloat(sa.outlineWidth);
  const rightOutlineLeft=b.left-parseFloat(sb.outlineOffset)-parseFloat(sb.outlineWidth);
  return {sameRow:Math.abs(a.top-b.top)<1,gap:b.left-a.right,
    dashed:getComputedStyle(blocked,'::before').borderStyle==='dashed'&&
      getComputedStyle(prioritized,'::before').borderStyle==='dashed',
    glowContained:sa.boxShadow.includes('inset')&&sb.boxShadow.includes('inset')&&
      ra.boxShadow==='none'&&rb.boxShadow==='none',
    haloLeavesNeighbourClear:leftHaloRight<b.left&&rightHaloLeft>a.right,
    haloBordersSeparated:leftHaloRight<rightHaloLeft,
    separated:leftOutlineRight<rightOutlineLeft,
    waiting:prioritized.getAttribute('aria-label').includes('waiting')&&
      waiting.getAttribute('aria-label').includes('waiting'),
    pulse:Boolean(prioritized.querySelector('[data-session-update-pulse]')),
    selected:blocked.getAttribute('aria-pressed')==='true',
    focused:document.activeElement===prioritized,
    focusVisible:prioritized.matches(':focus-visible')};
})()`;
