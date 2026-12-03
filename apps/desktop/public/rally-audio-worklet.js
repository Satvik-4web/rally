/**
 * RALLY 3.0 AudioWorklet Processor
 * - Replaces deprecated ScriptProcessorNode
 * - Maintains 500ms circular pre-roll ring buffer (prevents clipping first syllables)
 * - Applies biquad low-pass anti-aliasing filter before downsampling to 16 kHz
 * - Adaptive noise-floor RMS Voice Activity Detection (VAD) with ~700ms silence hangover
 */
class RallyVoiceWorkletProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetRate = 16000;
    this.inputRate = sampleRate || 48000;

    // 500ms pre-roll ring buffer at inputRate
    this.preRollCapacity = Math.floor(this.inputRate * 0.5);
    this.preRoll = new Float32Array(this.preRollCapacity);
    this.preRollWriteIdx = 0;
    this.preRollFilled = 0;

    // Adaptive noise floor & VAD state
    this.noiseFloor = 0.008;
    this.isSpeaking = false;
    this.silenceSamples = 0;
    this.maxSilenceSamples = Math.floor(this.inputRate * 0.72); // 720ms adaptive hangover
    this.speechChunks = [];
    this.totalSpeechSamples = 0;
    this.frameCounter = 0;

    // Low-pass IIR filter state (fc ~ 7200 Hz for 16kHz Nyquist)
    this.lpY1 = 0;
    this.lpY2 = 0;
    this.lpX1 = 0;
    this.lpX2 = 0;
    this._computeLowPassCoeffs(this.inputRate, 7200);
  }

  _computeLowPassCoeffs(fs, fc) {
    const clampedFc = Math.min(fc, fs * 0.42);
    const omega = (2 * Math.PI * clampedFc) / fs;
    const sn = Math.sin(omega);
    const cs = Math.cos(omega);
    const alpha = sn / (2 * 0.7071); // Butterworth Q = 1/sqrt(2)
    const b0 = (1 - cs) / 2;
    const b1 = 1 - cs;
    const b2 = (1 - cs) / 2;
    const a0 = 1 + alpha;
    const a1 = -2 * cs;
    const a2 = 1 - alpha;
    this.b0 = b0 / a0;
    this.b1 = b1 / a0;
    this.b2 = b2 / a0;
    this.a1 = a1 / a0;
    this.a2 = a2 / a0;
  }

  _lowPassAndDownsample(samples) {
    // 1. Apply biquad anti-aliasing LPF in-place on copy
    const filtered = new Float32Array(samples.length);
    for (let i = 0; i < samples.length; i++) {
      const x0 = samples[i];
      const y0 =
        this.b0 * x0 +
        this.b1 * this.lpX1 +
        this.b2 * this.lpX2 -
        this.a1 * this.lpY1 -
        this.a2 * this.lpY2;
      this.lpX2 = this.lpX1;
      this.lpX1 = x0;
      this.lpY2 = this.lpY1;
      this.lpY1 = y0;
      filtered[i] = y0;
    }

    // 2. Linear-interpolated resample to 16000 Hz
    if (this.inputRate === this.targetRate) {
      return filtered;
    }
    const ratio = this.inputRate / this.targetRate;
    const outLen = Math.floor(filtered.length / ratio);
    const out = new Float32Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const srcIdx = i * ratio;
      const idx0 = Math.floor(srcIdx);
      const idx1 = Math.min(idx0 + 1, filtered.length - 1);
      const frac = srcIdx - idx0;
      out[i] = filtered[idx0] * (1 - frac) + filtered[idx1] * frac;
    }
    return out;
  }

  _pushPreRoll(block) {
    for (let i = 0; i < block.length; i++) {
      this.preRoll[this.preRollWriteIdx] = block[i];
      this.preRollWriteIdx = (this.preRollWriteIdx + 1) % this.preRollCapacity;
      if (this.preRollFilled < this.preRollCapacity) this.preRollFilled++;
    }
  }

  _drainPreRoll() {
    const out = new Float32Array(this.preRollFilled);
    const start = (this.preRollWriteIdx - this.preRollFilled + this.preRollCapacity) % this.preRollCapacity;
    for (let i = 0; i < this.preRollFilled; i++) {
      out[i] = this.preRoll[(start + i) % this.preRollCapacity];
    }
    return out;
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0] || input[0].length === 0) return true;
    const block = input[0];

    // Compute RMS energy
    let sumSq = 0;
    for (let i = 0; i < block.length; i++) {
      sumSq += block[i] * block[i];
    }
    const rms = Math.sqrt(sumSq / block.length);
    const levelPct = Math.min(100, Math.round(rms * 420));

    // Adaptive noise floor update when silent
    const speechThreshold = Math.max(0.014, this.noiseFloor * 2.6);
    if (!this.isSpeaking && rms < speechThreshold) {
      this.noiseFloor = this.noiseFloor * 0.96 + rms * 0.04;
    }

    this.frameCounter++;
    if (this.frameCounter % 6 === 0) {
      this.port.postMessage({ type: "level", level: levelPct, rms, speaking: this.isSpeaking });
    }

    if (rms >= speechThreshold) {
      if (!this.isSpeaking) {
        this.isSpeaking = true;
        this.silenceSamples = 0;
        const pre = this._drainPreRoll();
        this.speechChunks = pre.length > 0 ? [pre] : [];
        this.totalSpeechSamples = pre.length;
        this.port.postMessage({ type: "vad_start" });
      }
      this.silenceSamples = 0;
      const copy = new Float32Array(block);
      this.speechChunks.push(copy);
      this.totalSpeechSamples += copy.length;
    } else if (this.isSpeaking) {
      const copy = new Float32Array(block);
      this.speechChunks.push(copy);
      this.totalSpeechSamples += copy.length;
      this.silenceSamples += block.length;

      // Cap single utterance at 12 seconds
      if (this.silenceSamples >= this.maxSilenceSamples || this.totalSpeechSamples >= this.inputRate * 12) {
        this.isSpeaking = false;
        this.silenceSamples = 0;
        const merged = new Float32Array(this.totalSpeechSamples);
        let offset = 0;
        for (const chunk of this.speechChunks) {
          merged.set(chunk, offset);
          offset += chunk.length;
        }
        this.speechChunks = [];
        this.totalSpeechSamples = 0;

        // Only emit if segment has meaningful speech beyond pre-roll (> 650ms total)
        if (merged.length > this.inputRate * 0.65) {
          const resampled16k = this._lowPassAndDownsample(merged);
          this.port.postMessage({ type: "utterance", samples: resampled16k, sampleRate: this.targetRate }, [resampled16k.buffer]);
        } else {
          this.port.postMessage({ type: "vad_end" });
        }
      }
    } else {
      this._pushPreRoll(block);
    }

    return true;
  }
}

registerProcessor("rally-voice-worklet", RallyVoiceWorkletProcessor);
