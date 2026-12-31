// Part of the live UI crawl (see harness.tsx); split into files so vitest runs them in parallel.
import { CRAWL_SHARDS, crawlSuite, useLiveHarness } from "./harness";

useLiveHarness();
crawlSuite(CRAWL_SHARDS.three);
