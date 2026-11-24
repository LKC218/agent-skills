// 将选用的控件挂在项目提供的容器里。模型、相机和渲染循环由调用方管理。
export function mountInspectionControls(host, {
  channels = [], wireframe = false, targets = [], clips = [], scrubbing = false,
  onViewChange, restoreStatic, requestDraw = () => {}
} = {}) {
  const hasView = channels.length > 0 || wireframe;
  if (hasView && typeof onViewChange !== 'function') throw new TypeError('查看工具需要 onViewChange');
  if (clips.length && typeof restoreStatic !== 'function') throw new TypeError('动画需要 restoreStatic');
  for (const clip of clips) {
    if (!(Number.isFinite(clip.duration) && clip.duration > 0) || typeof clip.apply !== 'function') {
      throw new TypeError('每段动画需要正数时长和按秒求姿态的 apply 函数');
    }
  }

  const panel = document.createElement('div');
  const lifetime = new AbortController();
  const listen = (node, event, fn) => node.addEventListener(event, fn, {signal: lifetime.signal});
  const view = {channel: channels[0]?.[0] ?? 'beauty', wire: 'off', target: targets[0]?.[0] ?? 'all'};
  const initialView = {...view};
  let clip = clips[0], time = 0, playing = false, start = 0, frame = 0, disposed = false;
  let playButton, slider, readout;

  function labelled(text, input) {
    const label = document.createElement('label');
    input.setAttribute('aria-label', text);
    label.append(text + ' ', input);
    panel.append(label);
    return input;
  }
  function select(label, choices, change) {
    const input = labelled(label, document.createElement('select'));
    for (const [value, name] of choices) input.add(new Option(name, value));
    listen(input, 'change', () => change(input.value));
  }
  function button(text, click) {
    const node = document.createElement('button');
    node.type = 'button';
    node.textContent = text;
    panel.append(node);
    listen(node, 'click', click);
    return node;
  }
  function updateUI() {
    if (playButton) playButton.textContent = playing ? '暂停' : time === 0 ? '播放' : time >= clip.duration ? '重播' : '继续';
    if (slider) {
      slider.max = clip.duration;
      slider.value = time;
      readout.value = time.toFixed(2) + ' 秒';
    }
  }
  function pause() {
    cancelAnimationFrame(frame);
    playing = false;
    updateUI();
  }
  function sample(seconds) {
    time = Math.max(0, Math.min(clip.duration, seconds));
    clip.apply(time);
    updateUI();
    requestDraw();
  }
  function tick() {
    if (!playing) return;
    const elapsed = (performance.now() - start) / 1000;
    sample(clip.loop ? elapsed % clip.duration : elapsed);
    if (!clip.loop && elapsed >= clip.duration) pause();
    if (playing) frame = requestAnimationFrame(tick);
  }
  function play() {
    if (time >= clip.duration) time = 0;
    start = performance.now() - time * 1000;
    playing = true;
    tick();
  }
  function reset() {
    pause();
    time = 0;
    restoreStatic();
    updateUI();
    requestDraw();
  }
  function seek(seconds) {
    if (disposed || !clip || !Number.isFinite(seconds)) throw new TypeError('请为已挂载的动画提供有效秒数');
    pause();
    sample(seconds);
  }
  function setView(key, value) {
    pause();
    view[key] = value;
    onViewChange({...view});
    requestDraw();
  }

  if (channels.length) select('查看通道', channels, v => setView('channel', v));
  if (wireframe) {
    select('线框', [['off', '关闭'], ['over', '叠加线框'], ['only', '纯线框']], v => setView('wire', v));
    if (targets.length > 1) select('线框对象', targets, v => setView('target', v));
  }
  if (clips.length) {
    if (clips.length > 1) select('动作', clips.map(c => [c.id, c.label]), id => {
      const resume = playing;
      reset();
      clip = clips.find(c => c.id === id);
      updateUI();
      if (resume) play();
    });
    playButton = button('播放', () => playing ? pause() : play());
    button('回到静态', reset);
    if (scrubbing) {
      slider = document.createElement('input');
      slider.type = 'range';
      slider.min = 0;
      slider.step = 'any';
      labelled('动作时间', slider);
      readout = document.createElement('output');
      panel.append(readout);
      listen(slider, 'input', () => seek(slider.valueAsNumber));
    }
  }
  if (panel.childElementCount) host.append(panel);
  updateUI();
  if (hasView) { onViewChange({...view}); requestDraw(); }
  function dispose() {
    if (disposed) return;
    disposed = true;
    pause();
    lifetime.abort();
    panel.remove();
    if (clips.length) restoreStatic();
    if (hasView) onViewChange({...initialView});
    requestDraw();
  }
  return {seek, dispose};
}
