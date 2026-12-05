/*
  VoxScore microphone capture (AudioWorklet), loaded by static/js/audio.js.

  Runs on the browser's audio thread and does as little as possible there: it copies the
  microphone samples into blocks of `hop` samples and posts each block to the page together
  with the audio-clock time of its first sample. The pitch analysis (McLeod Pitch Method) runs
  on the page, so heavy maths can never cause clicks or dropouts in the metronome or piano.

  Why a worklet: the old capture read an AnalyserNode from a setInterval timer, so every frame
  was stamped with a jittery wall-clock time, about 30 times a second. Blocks from here carry
  the exact sample position, which makes rhythm scoring and latency calibration precise, and
  the page can analyse about 60 frames a second.
*/
class VoxCapture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const hop = (options && options.processorOptions && options.processorOptions.hop) || 768;
    this.block = new Float32Array(hop);
    this.fill = 0;
    this.blockStart = 0;
  }

  process(inputs) {
    const input = inputs[0];
    const ch = input && input[0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      if (this.fill === 0) this.blockStart = currentFrame + i;
      this.block[this.fill++] = ch[i];
      if (this.fill === this.block.length) {
        // Transfer a copy; the page owns it from here.
        const out = this.block.slice();
        this.port.postMessage({ start: this.blockStart, data: out }, [out.buffer]);
        this.fill = 0;
      }
    }
    return true;
  }
}

registerProcessor("vox-capture", VoxCapture);
