/** @file Expose independent Issue-to-Codex options without rewriting manual drafts. */
import {PromptOptions, StudioCheckbox} from './common-controls';
import type {ComposerMemory, ComposerState} from './composer-memory';
import type {BasePullRequest} from './prompt-composer';

interface Props {
  memory: ComposerMemory;
  bundle: string;
  openPrs: readonly (BasePullRequest & {isDraft: boolean})[];
  arePrsCurrent: boolean;
  arePrsTruncated: boolean;
  refreshPrs: () => void;
  update: (change: Partial<ComposerState>) => void;
}

/**
 * Offer only current same-repository PRs, with an explicit partial-list notice.
 * @param memory Persistent prompt switches and selected base number.
 * @param bundle Repository-scoped issue bundle key.
 * @param openPrs Eligible same-repository heads.
 * @param arePrsCurrent Whether provider evidence is current enough to select.
 * @param arePrsTruncated Whether more open PRs may exist.
 * @param refreshPrs Request a bounded provider revalidation.
 * @param update Apply a control change while preserving manual text.
 * @returns Controls that leave a manual draft intact.
 */
export function CodexControls({memory, bundle, openPrs, arePrsCurrent, arePrsTruncated, refreshPrs, update}: Props) {
  const {verb, execPlan, shouldContinue, basePrNumbers} = memory.state;
  const selected = basePrNumbers.get(bundle);
  const isMissing = selected !== undefined && !openPrs.some((pr) => pr.number === selected);
  function setBasePr(value: string) {
    const next = new Map(basePrNumbers);
    if (value) next.set(bundle, Number(value));
    else next.delete(bundle);
    update({basePrNumbers: next});
  }
  return (
    <PromptOptions legend="Issue task">
      <label>
        Verb
        <select
          value={verb}
          onChange={(e) => {
            const next = e.target.value;
            if (next === 'design' || next === 'implement') update({verb: next});
          }}
        >
          <option value="implement">Implement</option>
          <option value="design">Design</option>
        </select>
      </label>
      <StudioCheckbox label="ExecPlan" checked={execPlan} onChange={(checked) => update({execPlan: checked})} />
      <StudioCheckbox
        label="Continue"
        checked={shouldContinue}
        onChange={(checked) => update({shouldContinue: checked})}
      />
      <label>
        Base PR
        <select aria-label="Base PR" value={selected ?? ''} onChange={(e) => setBasePr(e.target.value)}>
          <option value="">Default starting ref</option>
          {isMissing && (
            <option value={selected} disabled>
              #{selected} · no longer verified open
            </option>
          )}
          {openPrs.map((pr) => (
            <option key={pr.number} value={pr.number} disabled={!arePrsCurrent}>
              #{pr.number} {pr.title} · {pr.headRef}
              {pr.isDraft ? ' · draft' : ''}
            </option>
          ))}
        </select>
      </label>
      <button type="button" className="btn btn-sm" onClick={refreshPrs}>
        Refresh base PRs
      </button>
      {arePrsTruncated && <p role="status">PR list reached its page limit; some bases may be missing.</p>}
    </PromptOptions>
  );
}
