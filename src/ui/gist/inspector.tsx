/** @file Trace upstream and downstream dependencies from the selected anchor. */
import {HeatInspector} from './heatmap';
import {CopyButton} from '../issue-studio/dispatch-builder';
import {Badge, type Controls, Entries} from './ledger';
import type {Anchor} from './format';
import type {Index, Link} from './model';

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
/** List an anchor's entries, then any content written after a phase's steps or a step's tasks. */
function Notes({node}: {node: Anchor}) {
  const notes = 'trailing' in node ? [...node.entries, ...node.trailing] : node.entries;
  if (notes.length === 0) return null;
  return (
    <div className="insp-section">
      <h3 className="eyebrow">Structured entries</h3>
      <Entries entries={notes} isBlock />
    </div>
  );
}
/** Keep the CLI snippet copy-only. */
function Helper({node, path}: {node: Anchor; path: string}) {
  const command = `mapsplice complete ${path} ${node.number}`;
  return (
    <div className="insp-section">
      <h3 className="eyebrow">Manual CLI helper · copy only</h3>
      <code className="cli-box">{command}</code>
      <CopyButton text={command} label="Copy command" />
    </div>
  );
}
/** Show a composer link only when the selected anchor has a prompt target. */
function DraftLink({node, index}: {node: Anchor; index: Index}) {
  if ('tasks' in node)
    return (
      <a className="gist-btn gist-btn--primary" href="#roadmap-draft">
        Draft full step prompt ↓
      </a>
    );
  if (index.tasks.some((task) => task.number === node.number))
    return (
      <a className="gist-btn gist-btn--primary" href="#roadmap-draft">
        Draft prompt ↓
      </a>
    );
  return null;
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
          <DraftLink {...{node, index}} />
        </div>
        <HeatInspector result={controls.heatmap?.result} selected={selected} onLeave={controls.leave} />
        {index.facts(node).map((f) => (
          <section className="insp-section" key={f.label}>
            <h3>
              {f.label} · {f.state}
            </h3>
            <ul>
              {f.open.map((t) => (
                <li key={t.number}>
                  <code>{t.number}</code> {t.title}
                </li>
              ))}
            </ul>
          </section>
        ))}
        <Notes node={node} />
        <Dependencies label="Upstream requires" anchors={node.requires} controls={controls} />
        <Dependencies label="Downstream blocks" anchors={downstream.map((n) => n.number)} controls={controls} />
        {link && <Linked link={link} />}
        {'state' in node && <Helper {...{node, path}} />}
      </div>
    </aside>
  );
}

/** Distinguish numbered details from counted tasks and section headings. */
function anchorLabel(node: Anchor) {
  if (!('state' in node)) return `Section ${node.number}`;
  return `${node.number.split('.').length > 3 ? 'Detail' : 'Task'} ${node.number}`;
}
