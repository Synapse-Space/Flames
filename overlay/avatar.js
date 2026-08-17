const stage = document.getElementById('stage')
const orbEl = document.getElementById('orb')
const caption = document.getElementById('caption')
const routeTag = document.getElementById('route')

const STATE_STYLE = {
  idle: { color: '#4a7fff' },
  listening: { color: '#33d0ff' },
  thinking: { color: '#a86bff' },
  speaking: { color: '#33e6a0' },
  error: { color: '#ff5252' },
}
const STATES = Object.keys(STATE_STYLE)
const WS_URL = 'ws://127.0.0.1:8765'

let wave = null
let autoTimer = null
let currentState = 'idle'
let reply = ''
let captionTimer = null
let socket = null

function send (msg) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify(msg))
  }
}

function stopAuto () {
  if (autoTimer) {
    clearInterval(autoTimer)
    autoTimer = null
  }
}

// Idle and thinking have no live audio to react to, so a slow sine sweep
// stands in for "breathing" / "working on it" until real level events arrive.
function startAuto (base, swing, periodMs) {
  stopAuto()
  const t0 = performance.now()
  autoTimer = setInterval(() => {
    const phase = ((performance.now() - t0) / periodMs) * 2 * Math.PI
    wave.setAmplitude(base + swing * (0.5 + 0.5 * Math.sin(phase)))
  }, 60)
}

function makeWave (color) {
  if (wave) wave.dispose()
  wave = new SiriWave({
    container: orbEl,
    style: 'ios',
    color,
    width: 180,
    height: 90,
    speed: 0.18,
    amplitude: 0.3,
    autostart: true,
  })
}

function setState (value) {
  if (!STATE_STYLE[value]) value = 'idle'
  if (value === currentState && wave) return
  currentState = value
  stage.classList.remove(...STATES)
  stage.classList.add(value)
  makeWave(STATE_STYLE[value].color)
  if (value === 'idle') startAuto(0.25, 0.15, 4000)
  else if (value === 'thinking') startAuto(0.4, 0.3, 900)
  else stopAuto()
  if (value === 'error') wave.setAmplitude(0.05)
}

function setLevel (rms) {
  if (currentState !== 'listening' && currentState !== 'speaking') return
  const v = Math.min(1, Math.max(0, rms))
  wave.setAmplitude(0.4 + v * 1.6)
}

function showCaption (text) {
  caption.textContent = text
  caption.classList.add('show')
  clearTimeout(captionTimer)
  captionTimer = setTimeout(() => caption.classList.remove('show'), 6000)
}

function connect () {
  const ws = new WebSocket(WS_URL)
  socket = ws

  ws.onopen = () => routeTag.classList.remove('show')

  ws.onmessage = (ev) => {
    let msg
    try { msg = JSON.parse(ev.data) } catch { return }

    switch (msg.type) {
      case 'state':
        setState(msg.value)
        if (msg.value === 'listening') { reply = ''; showCaption('listening…') }
        break
      case 'level':
        setLevel(msg.rms)
        break
      case 'transcript':
        if (msg.text) showCaption(`“${msg.text}”`)
        break
      case 'reply':
        reply += msg.delta
        showCaption(reply)
        break
      case 'route':
        routeTag.textContent = msg.via
        routeTag.classList.add('show')
        break
      case 'error':
        setState('error')
        showCaption(msg.message)
        break
    }
  }

  // ponytail: fixed 2s reconnect, no backoff. The daemon is on localhost;
  // if this ever runs over a real network, add exponential backoff.
  ws.onclose = () => {
    setState('error')
    showCaption('daemon offline')
    setTimeout(connect, 2000)
  }
}

orbEl.addEventListener('mouseenter', () => window.flames.setHover(true))
orbEl.addEventListener('mouseleave', () => window.flames.setHover(false))
orbEl.addEventListener('click', () => send({ type: 'activate' }))

window.flames.onMoved((pos) => send({ type: 'move', x: pos.x, y: pos.y }))

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') send({ type: 'cancel' })
})

setState('idle')
connect()
