/**
 * The id a select starts on: the one chosen, else the first item's, else null.
 *
 * Read it while rendering instead of copying the first id into state when the
 * list arrives. A list already in the query cache never "arrives", so a copied
 * default is skipped and the select shows a first option the form does not hold.
 */
export function chosenOrFirst(
  chosen: number | null | undefined,
  items: readonly { id: number }[] | null | undefined,
): number | null {
  return chosen ?? items?.[0]?.id ?? null;
}
