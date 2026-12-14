/** The ifType numbers (1 to 1000) in a comma- or space-separated text, sorted, without repeats. */
export function parseSkipTypes(text: string): number[] {
  const numbers = text
    .split(/[\s,]+/)
    .filter(Boolean)
    .map((part) => Number(part))
    .filter((n) => Number.isInteger(n) && n >= 1 && n <= 1000);
  return [...new Set(numbers)].sort((a, b) => a - b);
}
