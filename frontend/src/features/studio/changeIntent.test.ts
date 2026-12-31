import { describe, expect, it } from "vitest";
import type { StateDoc } from "../../lib/api/types";
import { readChange } from "./changeIntent";

const state = {
  money: {savings:{value:4000000}},
  products: [{id:"meal",name:{en:"Meal"},price:{value:6000}}],
  plan:{daily_units:{meal:{value:30}}},
} as unknown as StateDoc;

describe("Business plan assistant", () => {
  it.each([
    ["My savings are now ₹25,000","savings",2500000],
    ["मेरी बचत अब २५००० है","savings",2500000],
    ["Reduce savings by 15000","savings",2500000],
    ["Increase price by ₹5","price",6500],
    ["Set the price to 65.50","price",6550],
    ["Daily target 12","daily",12],
    ["My budget is 1.2 lakh","savings",12000000],
  ] as const)("understands %s", (text,field,value) => {
    expect(readChange(text,state,0)).toMatchObject({field,value});
  });
  it.each(["anything", "25000", "savings 200 or 300", "budget -5", "sell 1.5 daily",
    "savings 10%", "price and savings 60", "reduce savings 1000", "not price 70",
    "daily ₹400", "budget 25,0", "my savings are 40000"])("asks for clarification on %s", text => {
    expect(()=>readChange(text,state,0)).toThrow();
  });
  it("accepts only a number after a shortcut",()=>{
    expect(readChange("75",state,0,"price").after).toBe("₹75");
  });
});
