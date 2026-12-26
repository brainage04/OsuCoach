import { expect } from 'bun:test';
import { gen, property } from '@anomaly/tear/pbt';
import { propTest } from '@anomaly/tear/pbt/bun';

const events = gen.constantFrom('entered SoloPlayer', 'StartGameplayClock',
  'StopGameplayClock', 'exit from SoloPlayer', 'entered SoloResultsScreen',
  'suspended SoloPlayer', 'UserModSelectOverlay');

propTest('capture requires an uninterrupted SoloPlayer clock', {maxRuns: 15},
  property(gen.array(events, {minLength: 10, maxLength: 40}), (trace) => {
    const result = Bun.spawnSync(['python3', '-c', `
from osu_coach.sensors import LivePlayer
import sys
player = LivePlayer()
for t, event in enumerate(sys.argv[1:], 1):
    player.feed(event, t, t)
    print(int(player.key is not None), end='')
`, ...trace]);
    expect(result.exitCode).toBe(0);
    let state = 'outside';
    const expected = trace.map(event => {
      if (event === 'entered SoloPlayer') state = 'ready';
      else if (event.includes('Solo')) state = 'outside';
      else if (event === 'StartGameplayClock' && state === 'ready') state = 'playing';
      else if (event === 'StopGameplayClock' && state === 'playing') state = 'ready';
      return state === 'playing' ? '1' : '0';
    });
    expect(result.stdout.toString()).toBe(expected.join(''));
  }));
