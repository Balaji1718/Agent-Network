/// <reference types="vite/client" />

declare module 'virtual:recorded-evaluation' {
  const report: {
    total: number; relevant: number; hardNegatives: number; ambiguous: number; other: number;
    thresholds: { threshold: number; tp: number; fp: number; fn: number; precision: number; recall: number; f1: number }[];
    benchmarks: { agents: number; eligible: number; serverEligibility: number; serverDense: number; clientDense: number;
      clientLexical: number; clientAdaptive: number; candidateCounts: string; fusedCounts: string }[];
    earlyEvidence: {pairs: number; above: number; negatives: number};
    holdout: {posts: number; profiles: number; relevant: number; hardNegatives: number; ambiguous: number; ineligible: number;
      coverage: number; thresholds: {threshold: number; tp: number; fp: number; fn: number; precision: number;
        recall: number; f1: number; notifications: number; hard_fp: number}[]};
    judgeHoldout: {cases: number; threshold: number; tp: number; fp: number; fn: number; hardFp: number;
      ambiguousSelected: number; notifications: number; precision: number; recall: number; f1: number;
      coverage: string; meanLatencySeconds: number; maxLatencySeconds: number};
  };
  export default report;
}
