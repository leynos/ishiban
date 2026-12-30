/** @file Apply ordinary recipe and context options without replacing hand-edited text. */
import type {ReactNode} from 'react';
import type {ComposerMemory} from './composer-memory';
import {ISSUE_CONTEXT_SKILL_OPTIONS, STUDIO_RECIPES, updatePromptSkillInstructions} from './prompt-composer';

interface Choice {
  label: string;
  checked: boolean;
  onChange: (checked: boolean) => void;
}

/**
 * Bind a named Studio checkbox to its owning prompt or command setting.
 * @param label Visible checkbox label.
 * @param checked Whether the option is selected.
 * @param onChange Update the owning setting.
 * @returns A native checkbox with its accessible label.
 */
export function StudioCheckbox({label, checked, onChange}: Choice) {
  return (
    <label>
      <input type="checkbox" checked={checked} onChange={(event) => onChange(event.target.checked)} /> {label}
    </label>
  );
}

/**
 * Group related prompt controls under a shared accessible name.
 * @param legend Name of the option group.
 * @param children Controls belonging to the group.
 * @returns A fieldset that wraps into additional rows on narrow screens.
 */
export function PromptOptions({legend, children}: {legend: string; children: ReactNode}) {
  return (
    <fieldset className="flex flex-wrap gap-x-3">
      <legend>{legend}</legend>
      {children}
    </fieldset>
  );
}

/** Render the grouped checkbox settings with their stable visible labels. */
function CheckboxGroup({legend, choices}: {legend: string; choices: Choice[]}) {
  return (
    <PromptOptions legend={legend}>
      {choices.map((choice) => (
        <StudioCheckbox key={choice.label} {...choice} />
      ))}
    </PromptOptions>
  );
}

const contextOptions = [
  ['includeCoderabbitPrompt', 'CodeRabbit'],
  ['includeRoadmapAnchors', 'Roadmap'],
  ['includePostInstructions', 'PR instructions']
] as const;

/**
 * Share the recipe, skills and context controls across all prompt modes.
 * @param memory Persistent choices and manual drafts.
 * @returns Controls that only replace the generated skills sentence in drafts.
 */
export function CommonControls({memory}: {memory: ComposerMemory}) {
  const {recipeId, skills, context, drafts} = memory.state;
  function toggle(values: string[], enabled: boolean) {
    const next = enabled ? [...skills, ...values] : skills.filter((skill) => !values.includes(skill));
    memory.update({
      skills: next,
      drafts: new Map([...drafts].map(([key, text]) => [key, updatePromptSkillInstructions(text, next)]))
    });
  }
  return (
    <>
      <label>
        Recipe
        <select value={recipeId} onChange={(e) => memory.update({recipeId: e.target.value})}>
          {STUDIO_RECIPES.map((recipe) => (
            <option key={recipe.id} value={recipe.id}>
              {recipe.name}
            </option>
          ))}
        </select>
      </label>
      <CheckboxGroup
        legend="Skills · codegraph-mcp included"
        choices={ISSUE_CONTEXT_SKILL_OPTIONS.map(({label, values}) => ({
          label,
          checked: values.every((skill) => skills.includes(skill)),
          onChange: (checked) => toggle(values, checked)
        }))}
      />
      <CheckboxGroup
        legend="Context"
        choices={contextOptions.map(([key, label]) => ({
          label,
          checked: context[key],
          onChange: (checked) => memory.update({context: {...context, [key]: checked}})
        }))}
      />
    </>
  );
}
