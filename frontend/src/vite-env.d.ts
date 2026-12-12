/// <reference types="vite/client" />

declare module 'virtual:recorded-evaluation' {
  const report: {
    total: number; relevant: number; hardNegatives: number; ambiguous: number; other: number;
    thresholds: { threshold: number; tp: number; fp: number; fn: number; precision: number; recall: number; f1: number }[];
    benchmarks: { agents: number; eligible: number; serverEligibility: number; serverDense: number; clientDense: number;
      clientLexical: number; clientAdaptive: number; candidateCounts: string; fusedCounts: string }[];
  };
  export default report;
}
