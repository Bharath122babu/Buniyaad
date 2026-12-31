import { beforeEach, describe, expect, it, vi } from "vitest";

import { flushQueue, useQueue } from "./queue";

describe("offline queue", () => {
  beforeEach(() => useQueue.setState({ items: [] }));

  it("sends in order and stops at the first failure", async () => {
    const add = useQueue.getState().add;
    add({ businessId: "b", date: "2026-12-27", fields: { units: { a: 1 } } });
    add({ businessId: "b", date: "2026-12-28", fields: { units: { a: 2 } } });
    add({ businessId: "b", date: "2026-12-29", fields: { units: { a: 3 } } });
    const api = {
      ledgerDraft: vi.fn().mockResolvedValueOnce({ entry_id: "1" }).mockRejectedValueOnce(new Error("net")),
      ledgerConfirm: vi.fn().mockResolvedValue({}),
    };
    const sent = await flushQueue(api as never);
    expect(sent).toBe(1);
    expect(api.ledgerDraft).toHaveBeenNthCalledWith(1, "b", { fields: { units: { a: 1 } }, date: "2026-12-27" });
    expect(useQueue.getState().items.map((i) => i.date)).toEqual(["2026-12-28", "2026-12-29"]);
    expect(useQueue.getState().items[0]!.lastError).toBe("net");
  });
});
