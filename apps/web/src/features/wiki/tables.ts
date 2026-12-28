/** The room that a block has for what is in it. */
function innerWidth(block: Element): number {
  const { paddingLeft, paddingRight } = getComputedStyle(block);
  return block.clientWidth - (parseFloat(paddingLeft) || 0) - (parseFloat(paddingRight) || 0);
}

function isTooWide(table: Element): boolean {
  // One that scrolls already is as wide as there is room for, and has the rest inside.
  if (table.classList.contains("is-wide-table")) return table.scrollWidth > table.clientWidth;
  let block = table.parentElement!;
  while (getComputedStyle(block).display === "inline" && block.parentElement) {
    block = block.parentElement;
  }
  // Less than a pixel is only rounding.
  return table.getBoundingClientRect().width > innerWidth(block) + 1;
}

/** Lets the tables that have no room scroll by themselves, and no others: see `wiki.css`. */
export function markWideTables(article: Element): void {
  // All are measured before any is changed, or each would have the page laid out again. A table in
  // another widens that one, which is then the one to scroll.
  const tables = [...article.querySelectorAll("table:not(.rsw-infobox)")];
  const verdicts = tables.map(isTooWide);
  tables.forEach((table, index) => table.classList.toggle("is-wide-table", verdicts[index]));
}

/** Now, and whenever the article gets another size: the reader was resized, or a part unfolded. */
export function watchTables(article: Element): () => void {
  markWideTables(article);
  const observer = new ResizeObserver(() => markWideTables(article));
  observer.observe(article);
  return () => observer.disconnect();
}
