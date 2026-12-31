export function missingPrices(brief: string, draft: string) {
  const numbers = (s: string) => Array.from(s.replace(/[०-९]/g,c=>String(c.charCodeAt(0)-2406))
    .matchAll(/(?:₹|\bINR\s*|\bRs\.?\s*)\s*(\d[\d,]*(?:\.\d+)?)/gi),
    m=>Number(m[1]!.replaceAll(",","")));
  const present = new Set(numbers(draft));
  return [...new Set(numbers(brief))].filter(n=>!present.has(n)).map(n=>"₹"+n.toLocaleString("en-IN"));
}
