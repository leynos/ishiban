/** @file Render one Mapsplice entry table inside a ledger button or as a semantic table. */
import type {EntryTable} from './model';

/**
 * Keep a phase or step table aligned inside a ledger heading button.
 *
 * HTML forbids `<table>` inside `<button>`, so the cells are spans in a CSS
 * grid with one column per header cell. Mapsplice pads or trims every body row
 * to the header width, so the grid never wraps a row into the next one.
 * @param table Header and body rows exactly as Mapsplice exported them.
 * @returns A span grid whose header cells are strong text.
 * @example
 * <PhrasingTable table={{header: ['Scope', 'Reason'], rows: [['UI', 'Later']]}} />;
 */
export function PhrasingTable({table}: {table: EntryTable}) {
  const columns = {gridTemplateColumns: `repeat(${table.header.length}, minmax(0, 1fr))`};
  return (
    <span className="entry-table" style={columns}>
      {table.header.map((cell, column) => (
        <strong className="entry-table__head" key={`head-${column}`}>
          {cell}
        </strong>
      ))}
      {table.rows.flatMap((row, index) => row.map((cell, column) => <span key={`${index}-${column}`}>{cell}</span>))}
    </span>
  );
}

/**
 * Give a table outside any button real row and column semantics.
 * @param table Header and body rows exactly as Mapsplice exported them.
 * @returns A table with column headers that assistive technology can announce.
 * @example
 * <SemanticTable table={{header: ['Scope', 'Reason'], rows: [['UI', 'Later']]}} />;
 */
export function SemanticTable({table}: {table: EntryTable}) {
  return (
    <div className="entry-table-wrap">
      <table className="entry-table entry-table--semantic">
        <thead>
          <tr>
            {table.header.map((cell, column) => (
              <th scope="col" key={`head-${column}`}>
                {cell}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {table.rows.map((row, index) => (
            <tr key={`row-${index}`}>
              {row.map((cell, column) => (
                <td key={`${index}-${column}`}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
