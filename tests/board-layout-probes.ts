/** @file Own browser probe expressions for board visual-cue geometry checks. */
import {Schema} from 'effect';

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
  sameBg: Schema.Boolean,
  sameBorder: Schema.Boolean,
  color: Schema.String,
  runningGlyph: Schema.String,
  awaitingGlyph: Schema.String
});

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
  const a=document.querySelector('button.session-mark.activity-awaiting-background');
  if(!r||!a)throw new Error('Missing running or awaiting-background mark');
  const rs=getComputedStyle(r),as=getComputedStyle(a);
  return {sameBg:as.backgroundColor===rs.backgroundColor,sameBorder:as.borderTopColor===rs.borderTopColor,
    color:as.color,runningGlyph:r.querySelector('span')?.textContent??'',awaitingGlyph:a.querySelector('span')?.textContent??''};
})()`;
