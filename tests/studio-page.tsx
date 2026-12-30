/** @file Mount Studio under an owner that keeps its edits, as the application does. */
import {IssueStudio} from '../src/ui/issue-studio/issue-studio';
import {useComposerMemory} from '../src/ui/issue-studio/composer-memory';

/**
 * Render Studio with edits that last until the test unmounts this component.
 * @param roadmap Whether to show the roadmap page in place of the issues.
 * @param isDemo Data mode to show.
 * @returns The Studio page for the leynos workspace.
 */
export function StudioPage({roadmap = false, isDemo}: {roadmap?: boolean; isDemo: boolean}) {
  return <IssueStudio roadmap={roadmap} isDemo={isDemo} memory={useComposerMemory(isDemo)} workspaceSlug="leynos" />;
}
