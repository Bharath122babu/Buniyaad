export type Item = { product: string; label: string; price: number | null };
export type Ticket = {
  key: string;
  day: string;
  customer: string;
  product: string;
  label: string;
  qty: number;
  total: number;
  paid: number;
  status: "reserved" | "delivered";
};
export type Board = {
  day: string;
  sales: number;
  margin: number | null;
  due: number;
  spent: number;
  receipts: { cash: number; UPI: number };
  products: (Item & {
    available: number;
    sold: number;
    reserved: number;
    short: number;
    cost: number | null;
    target: number | null;
  })[];
  orders: Ticket[];
  week: { day: string; sales: number; received: number; spent: number }[];
  activity: {
    key: string;
    kind: string;
    label: string;
    day: string;
    amount: number;
    qty?: number;
    method?: string;
    customer?: string;
  }[];
};
