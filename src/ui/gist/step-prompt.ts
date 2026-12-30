/** @file Prepare complete, source-bound step facts for the shared prompt renderer. */
import type {Phase, Step} from './format';
import {outline, type Task as SourceTask} from '../issue-studio/roadmap';
import {stepExcerpt} from './step-excerpt';

export interface StepPrompt {
  number: string;
  title: string;
  question: string | null;
  phaseNumber: string;
  phaseTitle: string;
  markdown: string;
  path: string;
  tasks: {
    number: string;
    text: string;
    block: string;
    checked: boolean;
    path: string;
    sections: NonNullable<SourceTask['sections']>;
  }[];
}

/** Require source blocks for every exported task, including hidden and closed ones.
 * @param phase Parent from the validated Mapsplice export.
 * @param step Selected child from that export.
 * @param markdown Original Markdown for the displayed revision.
 * @param path Verified document path.
 * @returns Complete prompt facts, or null when source cannot be verified.
 */
export function stepPrompt({
  phase,
  step,
  markdown,
  path
}: {
  phase: Phase;
  step: Step;
  markdown: string;
  path: string;
}): StepPrompt | null {
  const excerpt = stepExcerpt({markdown, phaseNumber: phase.number, stepNumber: step.number});
  if (!excerpt) return null;
  const sourceTasks = outline(excerpt);
  if (sourceTasks.length !== step.tasks.length) return null;
  const tasks = step.tasks.map((task, index) => {
    const source = sourceTasks[index];
    if (source?.anchor !== task.number) return null;
    return {
      number: task.number,
      text: task.title,
      block: source.lines.join('\n'),
      checked: task.state === 'done',
      path,
      sections: source.sections ?? []
    };
  });
  const completeTasks = tasks.filter((task): task is NonNullable<typeof task> => task !== null);
  if (completeTasks.length !== step.tasks.length) return null;
  return {
    number: step.number,
    title: step.title,
    question: step.question,
    phaseNumber: phase.number,
    phaseTitle: phase.title,
    markdown: excerpt,
    path,
    tasks: completeTasks
  };
}
