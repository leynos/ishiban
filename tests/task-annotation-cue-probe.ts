/** @file Measure adjacent annotation cues inside real Chromium. */
import {Schema} from 'effect';

export const HALO_PROBE = `(()=>{
  const mark=document.querySelector('button.session-mark[data-family-id="browser-task-1"]');
  if(!mark)throw new Error('Missing fixture mark');
  return {
    taskStatus:mark.getAttribute('data-task-status'),
    hasNote:mark.getAttribute('data-has-note'),
    boxShadow:getComputedStyle(mark).boxShadow,
    haloBorderStyle:getComputedStyle(mark,'::before').borderTopStyle,
    haloBorderColour:getComputedStyle(mark,'::before').borderTopColor,
    ariaLabel:mark.getAttribute('aria-label')??''
  };
})()`;

export const LAYOUT_HALO_PROBE = `(()=>{
  const mark=document.querySelector('button.session-mark[data-family-id="browser-task-1"],button.session-list-item[data-family-id="browser-task-1"]');
  if(!mark)throw new Error('Missing labelled task');
  const isList=mark.classList.contains('session-list-item');
  return {status:mark.getAttribute('data-task-status')??'',label:mark.getAttribute('aria-label')??'',
    glow:getComputedStyle(mark).boxShadow,
    ring:isList?getComputedStyle(mark).borderTopStyle:getComputedStyle(mark,'::before').borderTopStyle};
})()`;

export const PRESENTATION_READY_PROBE = `(()=>{
  const button=[...document.querySelectorAll('.presentation-control button')]
    .find(item=>item.textContent?.trim()==='Panorama');
  return !document.querySelector('.task-context-menu') &&
    getComputedStyle(document.body).pointerEvents!=='none' &&
    button instanceof HTMLButtonElement && !button.closest('[aria-hidden=true]');
})()`;

export const MENU_FOCUSED_PROBE = `(()=>{
  const menu=document.querySelector('.task-context-menu');
  return menu instanceof HTMLElement && getComputedStyle(menu).visibility==='visible' && menu.contains(document.activeElement);
})()`;

export const INSPECTOR_PROBE = `(()=>{
  const status=document.querySelector('#inspector-task-status');
  const note=document.querySelector('#inspector-task-note');
  const badge=document.querySelector('.task-status-badge--blocked');
  if(!status||!note)throw new Error('Missing inspector annotation controls');
  return {statusValue:status.value,noteValue:note.value,hasBadge:Boolean(badge)};
})()`;

export const PlainOutlineSchema = Schema.Struct({
  sameRow: Schema.Boolean,
  blockedStatus: Schema.NullOr(Schema.String),
  blockedSelected: Schema.Boolean,
  plainSelected: Schema.Boolean,
  focused: Schema.Boolean,
  focusVisible: Schema.Boolean,
  haloRight: Schema.Number,
  outlineLeft: Schema.Number
});

export const PLAIN_OUTLINE_PROBE = `(()=>{
  const blocked=document.querySelector('button.session-mark[data-family-id="browser-task-1"]');
  const plain=document.querySelector('button.session-mark[data-family-id="browser-task-2"]');
  if(!blocked||!plain)throw new Error('Missing adjacent task marks');
  const a=blocked.getBoundingClientRect(),b=plain.getBoundingClientRect();
  const halo=getComputedStyle(blocked,'::before'),style=getComputedStyle(plain);
  return {sameRow:Math.abs(a.top-b.top)<1,
    blockedStatus:blocked.getAttribute('data-task-status'),
    blockedSelected:blocked.getAttribute('aria-pressed')==='true',
    plainSelected:plain.getAttribute('aria-pressed')==='true',
    focused:document.activeElement===plain,focusVisible:plain.matches(':focus-visible'),
    haloRight:a.right-parseFloat(getComputedStyle(blocked).borderRightWidth)-parseFloat(halo.right),
    outlineLeft:b.left-parseFloat(style.outlineOffset)-parseFloat(style.outlineWidth)};
})()`;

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
