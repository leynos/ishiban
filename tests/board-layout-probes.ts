/** @file Own browser probe expressions for board visual-cue geometry checks. */
import {Schema} from 'effect';

export const GeometrySchema = Schema.Struct({
  mainHeight: Schema.Number,
  inspectorHeight: Schema.Number,
  mainRight: Schema.Number,
  inspectorLeft: Schema.Number,
  paddingRight: Schema.Number,
  rootFontSize: Schema.Number
});
export const ScrollPaneSchema = Schema.Struct({
  bottom: Schema.Number,
  viewportHeight: Schema.Number,
  pageHeight: Schema.Number,
  verticalOverflow: Schema.Number,
  left: Schema.Number,
  width: Schema.Number,
  content: Schema.Number,
  page: Schema.Number,
  viewport: Schema.Number
});
export const RepositoryLinkGeometrySchema = Schema.Struct({
  rootFont: Schema.Number,
  rows: Schema.Array(
    Schema.Struct({name: Schema.String, width: Schema.Number, height: Schema.Number, links: Schema.Number})
  )
});
export const MarkStylesSchema = Schema.Struct({evidence: Schema.String, activity: Schema.String, label: Schema.String});
export const StickyMarkSchema = Schema.Struct({
  covered: Schema.Boolean,
  headingShift: Schema.Number,
  padding: Schema.String
});
export const BankRectsSchema = Schema.Array(
  Schema.Struct({left: Schema.Number, right: Schema.Number, top: Schema.Number})
);
export const PulseBoundsSchema = Schema.Struct({
  cursor: Schema.Number,
  pulseWidth: Schema.Number,
  pulseHeight: Schema.Number,
  taskWidth: Schema.Number,
  taskHeight: Schema.Number,
  parentPosition: Schema.String,
  parentOverflow: Schema.String,
  display: Schema.String,
  animation: Schema.String
});

export const DOCKED_GEOMETRY_PROBE = `(()=>{
  const main=document.querySelector('.board-main').getBoundingClientRect();
  const inspector=document.querySelector('.session-inspector').getBoundingClientRect();
  const scroll=document.querySelector('.board-scroll');
  return {mainHeight:main.height,inspectorHeight:inspector.height,
    mainRight:main.right,inspectorLeft:inspector.left,
    paddingRight:Number.parseFloat(getComputedStyle(scroll).paddingRight),
    rootFontSize:Number.parseFloat(getComputedStyle(document.documentElement).fontSize)};
})()`;

export const SCROLL_PANE_PROBE = `(()=>{const s=document.querySelector('.board-scroll');
  s.scrollLeft=s.scrollWidth;
  return {left:s.scrollLeft,width:s.clientWidth,content:s.scrollWidth,
    bottom:s.getBoundingClientRect().bottom,viewportHeight:innerHeight,verticalOverflow:s.scrollHeight-s.clientHeight,
    pageHeight:document.documentElement.scrollHeight,
    page:document.documentElement.scrollWidth,viewport:innerWidth};})()`;

export const REPOSITORY_LINK_GEOMETRY_PROBE = `(()=>({
  rootFont:Number.parseFloat(getComputedStyle(document.documentElement).fontSize),
  rows:[...document.querySelectorAll('[data-repository-row]')].map((row)=>({
    name:row.getAttribute('data-repository-row'),
    width:row.querySelector('.repository-name').getBoundingClientRect().width,
    height:row.getBoundingClientRect().height,
    links:row.querySelectorAll('.repository-name a.repository-link').length
  }))
}))()`;

export const STICKY_MARK_PROBE = `(()=>{
  const mark=document.querySelector('button.session-mark');
  const pane=document.querySelector('.board-scroll');
  const heading=document.querySelector('.repository-name');const before=heading.getBoundingClientRect().left;
  pane.scrollLeft=80;
  const rect=mark.getBoundingClientRect();
  const top=document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2);
  return {covered:Boolean(top?.closest('.repository-name')),
    headingShift:heading.getBoundingClientRect().left-before,
    padding:getComputedStyle(document.querySelector('.board-banks')).paddingInlineStart};
})()`;

export const ModeViewSchema = Schema.Struct({
  workspace: Schema.String,
  connection: Schema.String,
  mark: Schema.String
});

export const MODE_VIEW_EXPRESSION = `(()=>({workspace:document.querySelector('.board-workspace')?.textContent??'',
  connection:document.querySelector('.source-health span')?.textContent??'',
  mark:document.querySelector('button.session-mark')?.getAttribute('aria-label')??''}))()`;

export const LIVE_CONNECTED_PREDICATE = `(() =>
  document.querySelector('.board-workspace')?.textContent?.includes('live-source-fixture')&&
  document.querySelector('.source-health span')?.textContent?.includes('Connected'))()`;

export const CutoutStyleSchema = Schema.Struct({
  content: Schema.String,
  width: Schema.Number,
  height: Schema.Number,
  position: Schema.String,
  top: Schema.NullOr(Schema.Number),
  right: Schema.NullOr(Schema.Number),
  edgeRgb: Schema.String,
  backgroundImage: Schema.String,
  keyCount: Schema.Number,
  keySize: Schema.Number,
  keyGlyphVisible: Schema.Boolean
});

export const BackgroundStyleSchema = Schema.Struct({
  runningBackground: Schema.String,
  runningImage: Schema.String,
  idleStriped: Schema.Boolean,
  sameBorder: Schema.Boolean,
  color: Schema.String,
  runningGlyph: Schema.String,
  awaitingGlyph: Schema.String
});

export const CodeRabbitStyleSchema = Schema.Struct({
  glyphDisplay: Schema.String,
  glyphText: Schema.String,
  rabbitDisplay: Schema.String,
  rabbitWidth: Schema.Number,
  markFontSize: Schema.Number,
  rabbitLoaded: Schema.Boolean
});

export const RevealScrollSchema = Schema.Struct({
  scrollLeft: Schema.Number,
  maxScrollLeft: Schema.Number,
  markLeft: Schema.Number,
  markRight: Schema.Number,
  clientRight: Schema.Number,
  stickyRight: Schema.Number
});

export const CLICK_RIGHT_EDGE_MARK_PROBE = `(()=>{
  const pane=document.querySelector('.board-scroll');
  const pr=pane.getBoundingClientRect();
  const marks=[...document.querySelectorAll('button.session-mark')].filter((m)=>{
    const r=m.getBoundingClientRect();
    return r.left>=pr.left&&r.right<=pr.right;
  });
  marks.sort((a,b)=>b.getBoundingClientRect().right-a.getBoundingClientRect().right);
  const target=marks[0];
  if(!target)throw new Error('No visible mark found');
  const r=target.getBoundingClientRect();
  if(r.right<=pr.right-340){
    const wider=[...document.querySelectorAll('button.session-mark')].find((m)=>m.getBoundingClientRect().right>pr.right);
    if(wider){
      pane.scrollLeft=Math.max(0,wider.getBoundingClientRect().right-pr.right+120);
      wider.click();
      return pane.scrollLeft;
    }
  }
  target.click();
  return pane.scrollLeft;
})()`;

export const REVEAL_SETTLED_PREDICATE = `(()=>{
  const p=document.querySelector('.board-scroll');
  const m=document.querySelector('button.session-mark[aria-pressed="true"]');
  if(!p||!m)return false;
  const pr=p.getBoundingClientRect(),mr=m.getBoundingClientRect();
  const clientRight=pr.left+p.clientLeft+p.clientWidth;
  const atEnd=Math.abs(p.scrollLeft-(p.scrollWidth-p.clientWidth))<1;
  const hasMargin=mr.right<=clientRight-32+1;
  const previous=p.dataset.revealProbeLeft;
  const isStable=previous!==undefined&&Math.abs(Number(previous)-p.scrollLeft)<0.05;
  p.dataset.revealProbeLeft=String(p.scrollLeft);
  p.dataset.revealProbeStable=String(isStable?Number(p.dataset.revealProbeStable||0)+1:0);
  return (hasMargin||atEnd)&&Number(p.dataset.revealProbeStable)>=2;
})()`;

export const REVEAL_SCROLL_PROBE = `(()=>{
  const pane=document.querySelector('.board-scroll');
  const mark=document.querySelector('button.session-mark[aria-pressed="true"]');
  if(!pane||!mark)throw new Error('Missing board-scroll or selected mark');
  const sticky=mark.closest('tr')?.querySelector('.repository-name');
  const pr=pane.getBoundingClientRect(),mr=mark.getBoundingClientRect();
  return {scrollLeft:pane.scrollLeft,maxScrollLeft:pane.scrollWidth-pane.clientWidth,
    markLeft:mr.left,markRight:mr.right,clientRight:pr.left+pane.clientLeft+pane.clientWidth,
    stickyRight:sticky?sticky.getBoundingClientRect().right:pr.left};
})()`;

/**
 * Build a probe expression checking a non-default PR target cut-out and the compact activity key.
 * @param selector CSS selector for the marked button to inspect.
 * @returns Browser evaluation snippet returning cut-out and activity-key geometry.
 */
export function cutoutProbeExpression(selector: string): string {
  return `(()=>{
    const mark=document.querySelector(${JSON.stringify(selector)});
    const keys=[...document.querySelectorAll('.board-summary__key .session-mark--key')];
    const key=document.querySelector('.board-summary__key .session-mark--key.activity-awaiting-background');
    if(!mark||!key)throw new Error('Missing non-default PR target or activity key mark');
    const pseudo=getComputedStyle(mark,'::after');
    const edge=getComputedStyle(mark).getPropertyValue('--mark-cutout-edge').trim()||'#71816f';
    const probe=document.createElement('span');
    probe.style.color=edge;
    document.body.append(probe);
    const edgeRgb=getComputedStyle(probe).color;
    probe.remove();
    const top=parseFloat(pseudo.top),right=parseFloat(pseudo.right);
    const ks=getComputedStyle(key),kg=getComputedStyle(key.querySelector('span'));
    return {content:pseudo.content,width:parseFloat(pseudo.width)||0,height:parseFloat(pseudo.height)||0,
      position:pseudo.position,top:Number.isFinite(top)?top:null,right:Number.isFinite(right)?right:null,
      edgeRgb,backgroundImage:pseudo.backgroundImage,
      keyCount:keys.length,keySize:parseFloat(ks.width)||0,keyGlyphVisible:kg.display!=='none'};
  })()`;
}

export const AWAITING_BACKGROUND_PROBE = `(()=>{
  const r=document.querySelector('button.session-mark.activity-running');
  const a=document.querySelector('button.session-mark.activity-awaiting-background[data-idle-automation="true"]');
  if(!r||!a)throw new Error('Missing running or awaiting-background mark');
  const rs=getComputedStyle(r),as=getComputedStyle(a);
  return {runningBackground:rs.backgroundColor,runningImage:rs.backgroundImage,
    idleStriped:as.backgroundImage.includes('repeating-linear-gradient'),sameBorder:as.borderTopColor===rs.borderTopColor,
    color:as.color,runningGlyph:r.querySelector('span')?.textContent??'',awaitingGlyph:a.querySelector('span')?.textContent??''};
})()`;

export const CODERABBIT_RABBIT_PROBE = `(()=>{
  const mark=document.querySelector('button.session-mark[data-coderabbit-review="true"]');
  if(!mark)throw new Error('Missing CodeRabbit-reviewed idle mark');
  const glyph=mark.querySelector('.session-mark__glyph');
  const rabbit=mark.querySelector('img.session-mark__rabbit');
  if(!glyph||!rabbit)throw new Error('Missing glyph or rabbit image');
  const gs=getComputedStyle(glyph),rs=getComputedStyle(rabbit),ms=getComputedStyle(mark);
  return {glyphDisplay:gs.display,glyphText:glyph.textContent??'',rabbitDisplay:rs.display,
    rabbitWidth:parseFloat(rs.width)||0,markFontSize:parseFloat(ms.fontSize)||0,
    rabbitLoaded:rabbit.complete&&rabbit.naturalWidth>0};
})()`;
export const FailedReviewCueSchema = Schema.Struct({
  rabbitDisplay: Schema.String,
  failureDisplay: Schema.String,
  failureText: Schema.String
});
