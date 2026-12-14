/** @file Shared capability heading for the Studio pages, styled by `app-header.css`. */
import type {ReactNode} from 'react';

/** Right-hand notes naming how the page reads its data and what it never does. */
export interface Edition {
  /** Access verb, for example `READ` or `PARSER`. */
  readonly access: string;
  /** The command or service the page reads from. */
  readonly source: string;
  /** The page's boundary, for example that commands are never run. */
  readonly boundary: string;
}

interface Props {
  /** Short capability label shown above the title. */
  readonly eyebrow: string;
  /** The page's level-one heading. */
  readonly title: string;
  /** One-sentence description of what the page does. */
  readonly description: ReactNode;
  /** Right-hand notes about the page's source and boundary. */
  readonly edition: Edition;
  /** Page-level actions, such as a refresh button. */
  readonly children?: ReactNode;
}

/**
 * Render the paper-and-ink heading shared by every Studio page.
 * @param props Heading text, edition notes and optional actions.
 * @returns A banner-style header for the page's main region.
 * @example
 * <PageHeading
 *   eyebrow="Capability 03 / Transcripts"
 *   title="Lody Session Viewer."
 *   description="Read history."
 *   edition={{access: 'READ', source: 'lody session history --json', boundary: 'Read-only'}}
 * >
 *   <button type="button">Refresh</button>
 * </PageHeading>
 */
export function PageHeading(props: Props) {
  const {eyebrow, title, description, edition, children} = props;
  return (
    <header className="page-heading">
      <div>
        <span className="page-heading__eyebrow">{eyebrow}</span>
        <h1 className="page-heading__title">{title}</h1>
        <p className="page-heading__description">{description}</p>
      </div>
      <div className="page-heading__side">
        <div className="page-heading__edition">
          {edition.access} · <strong>{edition.source}</strong>
          <br />◆ {edition.boundary}
        </div>
        {children}
      </div>
    </header>
  );
}
