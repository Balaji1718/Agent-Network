import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import type { Plugin } from 'vite';

const source = new URL('../tests/fixtures/phase-6.6-relevance.json', import.meta.url);
const scores = new URL('../tests/fixtures/phase-6.6-relevance-results.json', import.meta.url);
const handoff = new URL('../docs/phase-6.6-handoff.md', import.meta.url);
const earlier = new URL('../tests/fixtures/routing-score-cases.json', import.meta.url);
const heldoutLabels = new URL('../tests/fixtures/phase-6.8-holdout.json', import.meta.url);
const heldoutScores = new URL('../tests/fixtures/phase-6.8-holdout-results.json', import.meta.url);
const judgeHoldout = new URL('../tests/fixtures/phase-6.8-judge-holdout.json', import.meta.url);
const name = 'virtual:recorded-evaluation';

function compileJudgeHoldout() {
  const data = JSON.parse(readFileSync(judgeHoldout, 'utf8')) as {
    cases_evaluated: number; threshold: number; tp: number; fp: number; fn: number;
    hard_fp: number; ambiguous_selected: number; notifications: number;
    precision: number; recall: number; f1: number; candidate_coverage: string;
    mean_latency_seconds: number; max_latency_seconds: number;
  };
  return {
    cases: data.cases_evaluated, threshold: data.threshold, tp: data.tp, fp: data.fp, fn: data.fn,
    hardFp: data.hard_fp, ambiguousSelected: data.ambiguous_selected, notifications: data.notifications,
    precision: data.precision, recall: data.recall, f1: data.f1, coverage: data.candidate_coverage,
    meanLatencySeconds: data.mean_latency_seconds, maxLatencySeconds: data.max_latency_seconds,
  };
}

function compileHoldout() {
  const input = readFileSync(heldoutLabels, 'utf8').replaceAll('\r\n', '\n');
  const cache = JSON.parse(readFileSync(heldoutScores, 'utf8'));
  const report = cache.report;
  if (!report || report.cases_scored !== report.cases_total || createHash('sha256').update(input).digest('hex') !== cache.dataset_sha256) {
    throw new Error('Phase 6.8 held-out evidence is incomplete or its labels changed.');
  }
  return {
    posts: report.cases_scored, profiles: report.profile_count, relevant: report.label_counts.relevant,
    hardNegatives: report.label_counts.hard, ambiguous: report.label_counts.ambiguous, ineligible: report.label_counts.ineligible,
    coverage: report.coverage.fused,
    thresholds: Object.entries(report.thresholds).map(([threshold, fields]) => {
      const {tp, fp, fn, precision, recall, f1, notifications, hard_fp} = fields as Record<string, number>;
      return {threshold: Number(threshold), tp, fp, fn, precision, recall, f1, notifications, hard_fp};
    }),
  };
}

function compileReport() {
  const input = readFileSync(source, 'utf8').replaceAll('\r\n', '\n');
  const dataset = JSON.parse(input) as {
    profiles: Record<string, string>;
    cases: { id: string; relevant: string[]; hard_negatives: string[]; ambiguous: string[] }[];
  };
  const cache = JSON.parse(readFileSync(scores, 'utf8')) as { dataset_sha256: string; rerank: Record<string, { scores: Record<string, number> }> };
  if (createHash('sha256').update(input).digest('hex') !== cache.dataset_sha256) throw new Error('Recorded relevance labels and scores do not match.');
  const thresholds = [.50, .60, .65, .68, .70, .73, .75, .78, .80, .85, .90].map(threshold => {
    let tp = 0, fp = 0, fn = 0;
    for (const test of dataset.cases) {
      const pairs = Object.entries(cache.rerank[test.id].scores);
      if (pairs.length !== Object.keys(dataset.profiles).length) throw new Error('Incomplete recorded relevance case.');
      const accepted = pairs.filter(([, score]) => score >= threshold)
        .sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1)).slice(0, 5);
      const matches = accepted.filter(([agent]) => test.relevant.includes(agent)).length;
      tp += matches;
      fp += accepted.length - matches;
      fn += test.relevant.length - matches;
    }
    return { threshold, tp, fp, fn, precision: tp + fp ? tp / (tp + fp) : 0,
      recall: tp / (tp + fn), f1: tp ? 2 * tp / (2 * tp + fp + fn) : 0 };
  });
  const published = readFileSync(handoff, 'utf8').split('## PostgreSQL retrieval benchmark')[1].split('## Verification')[0];
  const [client, server] = published.split('| Agents | Server');
  const numericRows = (table: string) => table.split(/\r?\n/).filter(line => /^\| (100|1,000|10,000) \|/.test(line))
    .map(line => line.split('|').slice(1, -1).map(cell => cell.trim().replaceAll(',', '')));
  const servers = numericRows(server);
  const benchmarks = numericRows(client).map(row => {
    const serverRow = servers.find(candidate => candidate[0] === row[0]);
    if (!serverRow) throw new Error('Recorded benchmark timing is missing.');
    return { agents: Number(row[0]), eligible: Number(row[1]), serverEligibility: Number(serverRow[1]),
      serverDense: Number(serverRow[2].split(' / ')[0]), clientDense: Number(row[3].split(' / ')[0]),
      clientLexical: Number(row[3].split(' / ')[1]), clientAdaptive: Number(row[4].split(' / ')[1]),
      candidateCounts: row[5], fusedCounts: row[6] };
  });
  if (benchmarks.length !== 3 || benchmarks.some(row => !Number.isFinite(row.clientAdaptive))) {
    throw new Error('Recorded benchmark table was not recognized.');
  }
  const total = dataset.cases.length * Object.keys(dataset.profiles).length;
  const count = (kind: 'relevant' | 'hard_negatives' | 'ambiguous') => dataset.cases.reduce((sum, row) => sum + row[kind].length, 0);
  const earlierCases = JSON.parse(readFileSync(earlier, 'utf8')).cases as { relevant: boolean; rerank_score: number }[];
  const earlyEvidence = { pairs: earlierCases.length, above: earlierCases.filter(pair => pair.rerank_score >= .75).length,
    negatives: earlierCases.filter(pair => !pair.relevant).length };
  return { total, relevant: count('relevant'), hardNegatives: count('hard_negatives'), ambiguous: count('ambiguous'),
    other: total - count('relevant') - count('hard_negatives') - count('ambiguous'), thresholds, benchmarks,
    earlyEvidence, holdout: compileHoldout(), judgeHoldout: compileJudgeHoldout() };
}

export function recordedEvaluation(): Plugin {
  return {
    name: 'recorded-evaluation',
    resolveId(id) { if (id === name) return `\0${id}`; },
    load(id) {
      if (id !== `\0${name}`) return;
      for (const artifact of [source, scores, handoff, earlier, heldoutLabels, heldoutScores, judgeHoldout]) this.addWatchFile(fileURLToPath(artifact));
      return `export default ${JSON.stringify(compileReport())}`;
    },
  };
}
