import {expect,it} from "vitest";
import {missingPrices} from "./priceReview";
it("flags a dropped price or a similar but incorrect price",()=>{
  expect(missingPrices("Thali ₹60","शनिवार को घर जैसा स्वाद पाएं।")).toEqual(["₹60"]);
  expect(missingPrices("Thali ₹60","₹600")).toEqual(["₹60"]);
});
it("recognizes Hindi and English amounts",()=>{
  expect(missingPrices("₹60 and INR 1,200","₹६० and Rs. 1200")).toEqual([]);
});
