import { expect, afterAll, test } from 'bun:test';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { gen, property } from '@anomaly/tear/pbt';
import { propTest } from '@anomaly/tear/pbt/bun';

const dir = mkdtempSync(`${tmpdir()}/drill-`);
afterAll(() => rmSync(dir, { recursive: true }));
const binary = `${dir}/test`;
const build = Bun.spawnSync(['c++', '-std=c++20', `${import.meta.dir}/drill.cpp`, '-o', binary]);
if (build.exitCode) throw new Error(build.stderr.toString());

test('tap intervals, cursor history and progression boundaries', () => {
  expect(Bun.spawnSync([binary]).exitCode).toBe(0);
});

propTest('drill speed follows consecutive attempts until the target clears',
  property(gen.array(gen.constantFrom(0, 1, 2, 3, 4, 9), {minLength: 12, maxLength: 60}), misses => {
    const run = Bun.spawnSync([binary, misses.join('')]);
    expect(run.exitCode).toBe(0);
    let percent = 135;
    const expected = [];
    for (const count of misses) {
      if (count <= 1 && percent === 150) {
        expected.push('clear');
        break;
      }
      if (count <= 1) percent += 5;
      if (count >= 4) percent = Math.max(100, percent - 5);
      expected.push((percent / 100).toFixed(2));
    }
    expect(run.stdout.toString().trim().split('\n')).toEqual(expected);
  }));

propTest('gallops, doubles and low accuracy override a zero-miss pass',
  property(gen.array(gen.constantFrom('g', 'd', 'a', 'r', 'p'), {minLength: 12, maxLength: 60}), attempts => {
    const run = Bun.spawnSync([binary, attempts.join(''), 'stamina']);
    expect(run.exitCode).toBe(0);
    let percent = 135;
    const expected = [];
    for (const attempt of attempts) {
      if (attempt === 'p' && percent === 150) {
        expected.push('clear');
        break;
      }
      if (attempt === 'p') percent += 5;
      if ('gda'.includes(attempt)) percent = Math.max(100, percent - 5);
      expected.push((percent / 100).toFixed(2));
    }
    expect(run.stdout.toString().trim().split('\n')).toEqual(expected);
  }));
