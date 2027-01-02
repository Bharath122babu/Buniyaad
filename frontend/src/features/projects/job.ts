export const jobKey = (owner: string | null, id: string) =>
  "buniyaad.job." + owner + "." + id;

export function jobStatus(result: string) {
  if (result.startsWith("Cancelled")) return "Cancelled";
  if (result.startsWith("Stopped")) return "Stopped or timed out";
  if (result.startsWith("Exit 0 ")) return "Finished · review changes";
  if (/rate.limit|quota|usage limit|too many requests|\b429\b/i.test(result))
    return "Provider limit";
  return "Failed · check output";
}
