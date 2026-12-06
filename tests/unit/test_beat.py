import numpy as np

from couchside.core.beat import BeatDetector

SR, BLOCK = 22050, 1024


def kicks(seconds=6.0, bpm=120, amp=0.8, seed=1):
    """A kick drum (decaying 60 Hz thump) on every beat, over a steady chord and noise."""
    rng = np.random.default_rng(seed)
    n = int(SR * seconds)
    t = np.arange(n) / SR
    out = 0.15 * amp * (np.sin(2 * np.pi * 440 * t) + np.sin(2 * np.pi * 660 * t))
    out += 0.03 * amp * rng.standard_normal(n)
    period = 60.0 / bpm
    kick_t = np.arange(int(0.15 * SR)) / SR
    kick = amp * np.sin(2 * np.pi * 60 * kick_t) * np.exp(-kick_t * 30)
    for start in np.arange(0.25, seconds - 0.2, period):
        i = int(start * SR)
        out[i:i + len(kick)] += kick[: n - i]
    return out.astype(np.float32)


def run(signal):
    d = BeatDetector(SR, BLOCK)
    beats, levels = [], []
    for k in range(len(signal) // BLOCK):
        level, beat = d.feed(signal[k * BLOCK:(k + 1) * BLOCK])
        levels.append(level)
        if beat:
            beats.append(k * BLOCK / SR)
    return beats, levels


def test_finds_the_beat_at_120_bpm():
    beats, _ = run(kicks())
    assert 9 <= len(beats) <= 12, beats
    gaps = np.diff(beats[1:])
    assert abs(float(np.median(gaps)) - 0.5) < 0.06


def test_quiet_music_still_pulses():
    beats, levels = run(kicks(amp=0.01))
    assert 9 <= len(beats) <= 12
    assert max(levels[40:]) > 0.5  # automatic gain


def test_silence_is_still():
    beats, levels = run(np.zeros(SR * 4, np.float32))
    assert beats == [] and max(levels) == 0.0


def test_a_steady_tone_has_no_beat():
    t = np.arange(SR * 4) / SR
    beats, _ = run((0.5 * np.sin(2 * np.pi * 80 * t)).astype(np.float32))
    assert len(beats) <= 1


def test_level_is_between_0_and_1_and_follows_the_kicks():
    _, levels = run(kicks())
    assert all(0.0 <= v <= 1.0 for v in levels)
    assert max(levels[20:]) - min(levels[20:]) > 0.3  # it moves with the music


def test_stereo_or_odd_blocks_are_accepted():
    d = BeatDetector(SR, BLOCK)
    level, beat = d.feed(np.zeros((BLOCK, 2), np.float32))
    assert level == 0.0 and beat is False
    d.feed(np.zeros(300, np.float32))  # a short block doesn't crash


def bars_for(signal):
    d = BeatDetector(SR, BLOCK)
    for k in range(len(signal) // BLOCK):
        d.feed(signal[k * BLOCK:(k + 1) * BLOCK])
    return d.bars


def tone(hz, seconds=1.0, amp=0.5):
    t = np.arange(int(SR * seconds)) / SR
    return (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)


def test_bars_are_64_and_still_in_silence():
    assert len(BeatDetector(SR, BLOCK).bars) == 64   # before any audio
    bars = bars_for(np.zeros(SR, np.float32))
    assert len(bars) == 64 and not bars.any()


def test_bars_follow_the_pitch():
    low, high = bars_for(tone(100)), bars_for(tone(5000))
    assert int(np.argmax(low)) < 16 and low.max() > 0.5
    assert int(np.argmax(high)) >= 40 and high.max() > 0.5


def test_bars_stay_in_range_for_loud_noise():
    bars = bars_for(np.random.default_rng(2).uniform(-1, 1, SR).astype(np.float32))
    assert bars.min() >= 0 and bars.max() <= 1.15


def test_quiet_music_fills_the_bars_too():
    assert bars_for(tone(100, amp=0.01)).max() > 0.5


def test_tempo_is_the_median_gap_between_recent_beats():
    from couchside.core.beat import TempoTracker
    t = TempoTracker()
    assert t.bpm(0.0) == TempoTracker.RESTING            # nothing heard yet
    for i in range(6):
        t.beat(i * 0.5)                                  # 120 BPM
    assert t.bpm(2.6) == 120.0
    t.beat(2.5 + 0.1)                                    # one stray beat doesn't move it
    assert t.bpm(2.7) == 120.0
    for i in range(1, 10):
        t.beat(2.6 + i * 0.4)                            # the song speeds up to 150
    assert t.bpm(6.3) == 150.0


def test_tempo_ignores_gaps_too_long_or_short_and_rests_in_silence():
    from couchside.core.beat import TempoTracker
    t = TempoTracker()
    for s in (0.0, 0.5, 1.0, 5.0, 5.5, 6.0, 6.1):        # 4 s pause and a 0.1 s double hit
        t.beat(s)
    assert t.bpm(6.2) == 120.0
    assert t.bpm(6.1 + 3.5) == TempoTracker.RESTING      # no beat for 3 s: slow again
    t.reset()
    assert t.bpm(6.2) == TempoTracker.RESTING


def test_a_block_longer_than_expected_uses_its_newest_samples():
    import numpy as np

    from couchside.core.beat import BeatDetector
    d, same = BeatDetector(48000, 1024), BeatDetector(48000, 1024)
    t = np.arange(4096) / 48000
    long_block = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    assert d.feed(long_block) == same.feed(long_block[-1024:])
    assert list(d.bars) == list(same.bars)
