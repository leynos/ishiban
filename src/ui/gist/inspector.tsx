/** @file Trace upstream and downstream dependencies from the selected anchor. */
import {CopyButton} from '../issue-studio/dispatch-builder';
import {Badge, type Controls, Entries} from './ledger';
import type {Anchor, Link} from './model';

/** Keep unresolved references visible even when their target is absent. */
function Dependencies({anchors, controls, label}: {anchors: readonly string[]; controls: Controls; label: string}) {
  return (
    <div className="insp-section">
      <h3 className="eyebrow">
        {label} ({anchors.length})
      </h3>
      {anchors.map((n) => {
        const target = controls.index.nodes.get(n);
        return (
          <button key={n} className="dep-btn" type="button" disabled={!target} onClick={() => controls.jump(n)}>
            <span>
              <strong className="mono">{n}</strong> {target?.title ?? 'Unresolved'}
            </span>
            {controls.index.complete(n) ? <span className="tag">✓ MET</span> : '→'}
          </button>
        );
      })}
    </div>
  );
}
/** Present the matched PR evidence without deriving workflow stage from activity. */
function Linked({link}: {link: Link}) {
  return (
    <div className="insp-section">
      <h3 className="eyebrow">Linked Ishiban session</h3>
      <div className="linked-card">
        <b className="mono">
          ↗ {link.pr} · {link.stage}
        </b>
        <strong>{link.title}</strong>
        <span className="mono">{link.id}</span>
      </div>
    </div>
  );
}
/** Keep the CLI snippet copy-only and explain simulation scope. */
function Helper({node, path, controls}: {node: Anchor; path: string; controls: Controls}) {
  const command = `mapsplice complete ${path} ${node.number}`;
  return (
    <div className="insp-section">
      <h3 className="eyebrow">Manual CLI helper · copy only</h3>
      <code className="cli-box">{command}</code>
      <div className="flex flex-wrap gap-2">
        <CopyButton text={command} label="Copy command" />
        <button className="gist-btn" type="button" onClick={() => controls.toggle(node.number)}>
          Simulate {controls.index.complete(node.number) ? 'open' : 'done'}
        </button>
      </div>
    </div>
  );
}
/**
 * Inspect any level without losing the selected repository.
 * @param controls Indexed task and relationship actions.
 * @param path Verified repository-relative roadmap filename.
 * @returns The right-hand inspector.
 */
export function Inspector({controls, path}: {controls: Controls; path: string}) {
  const {selected, index} = controls;
  const node = index.nodes.get(selected);
  const link = index.sessions.get(selected);
  const downstream = index.children.get(selected) ?? [];
  if (!node) return <aside className="studio-inspector">Select a task.</aside>;
  return (
    <aside className="studio-inspector" aria-label="Anchor inspector">
      <div className="pane-bar">
        <span>Anchor inspector</span>
        <code>{anchorLabel(node)}</code>
      </div>
      <div className="pane-scroll">
        <div className="insp-section">
          <div className="linked-card__top">
            <span className="anchor-code">{node.number}</span>
            {'state' in node && <Badge status={index.status(node)} />}
          </div>
          <h2 className="insp-title">{node.title}</h2>
          {'state' in node && (
            <a className="gist-btn gist-btn--primary" href="#roadmap-draft">
              Draft prompt ↓
            </a>
          )}
        </div>
        {node.entries.length > 0 && (
          <div className="insp-section">
            <h3 className="eyebrow">Structured entries</h3>
            <Entries entries={node.entries} />
          </div>
        )}
        <Dependencies label="Upstream requires" anchors={node.requires} controls={controls} />
        <Dependencies label="Downstream blocks" anchors={downstream.map((n) => n.number)} controls={controls} />
        {link && <Linked link={link} />}
        {'state' in node && <Helper {...{node, path, controls}} />}
      </div>
    </aside>
  );
}

/** Distinguish sections from tasks without conflating their completion counts. */
function anchorLabel(node: Anchor) {
  return `${'state' in node ? 'Task' : 'Section'} ${node.number}`;
}
