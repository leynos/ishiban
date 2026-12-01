/** @file Own the browser probe expressions used by middle-click navigation tests. */

/** Install the recording `window.open` and middle-button mousedown probe. */
export const PROBE_EXPRESSION = `(()=>{
  window.__ishibanProbe={opens:[],mousedowns:[],nativeOpen:window.open,passthrough:false};
  window.open=(url,target,features)=>{
    window.__ishibanProbe.opens.push({url:String(url),target:String(target),features:String(features)});
    if(!window.__ishibanProbe.passthrough)return null;
    return window.__ishibanProbe.nativeOpen.call(window,url,target,features);
  };
  window.__ishibanProbe.mousedownHandler=(event)=>{
    if(event.button!==1)return;
    const button=event.target instanceof Element?event.target.closest('button'):null;
    window.__ishibanProbe.mousedowns.push({
      family:button?.getAttribute('data-family-id')??null,
      defaultPrevented:event.defaultPrevented
    });
  };
  document.addEventListener('mousedown',window.__ishibanProbe.mousedownHandler);
  return true;
})()`;

/** Restore the native opener and remove the probe's recorded mousedown listener. */
export const RESTORE_PROBE_EXPRESSION = `(()=>{
  const probe=window.__ishibanProbe;
  if(!probe)return false;
  window.open=probe.nativeOpen;
  document.removeEventListener('mousedown',probe.mousedownHandler);
  return true;
})()`;
