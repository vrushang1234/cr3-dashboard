import { readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const srcDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', '..', 'src');

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const p = path.join(dir, name);
    return statSync(p).isDirectory() ? walk(p) : [p];
  });
}

const sources = walk(srcDir)
  .filter((f) => /\.(ts|tsx)$/.test(f))
  .map((f) => ({ file: path.relative(srcDir, f).split(path.sep).join('/'), file_abs: f }));

describe('API types are never written by hand (api.md 10)', () => {
  it('nothing outside src/api imports from generated/', () => {
    const offenders = sources
      .filter((s) => !s.file.startsWith('api/'))
      .filter((s) => /from\s+['"][^'"]*generated\//.test(readFileSync(s.file_abs, 'utf-8')))
      .map((s) => s.file);
    expect(offenders).toEqual([]);
  });

  it('no model, message or error-code name is declared outside src/api', () => {
    const names = [
      'Bootstrap',
      'RobotDescriptor',
      'RobotState',
      'RobotStateName',
      'Event',
      'PlotMessage',
      'RecordingInfo',
      'SelfTestStatus',
      'SelfTestResult',
      'StoredFile',
      'ErrorBody',
      'ErrorCode',
      'FeedbackInfo',
      'Alarm',
      'LinkInfo',
      'HealthInfo',
    ];
    const pattern = new RegExp(`\\b(interface|type|class|enum)\\s+(${names.join('|')})\\b`);
    const offenders = sources
      .filter((s) => !s.file.startsWith('api/'))
      .filter((s) => pattern.test(readFileSync(s.file_abs, 'utf-8')))
      .map((s) => s.file);
    expect(offenders).toEqual([]);
  });
});
