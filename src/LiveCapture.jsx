import React, { useEffect, useRef, useState } from 'react';
import { Camera, CircleStop, LoaderCircle, ShieldAlert } from 'lucide-react';

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000';

async function getErrorMessage(response) {
  try {
    const body = await response.json();
    return body.detail || `Request failed (${response.status}).`;
  } catch {
    return `Request failed (${response.status}).`;
  }
}

function LiveCapture({ onEvidence, onSessionChange, onActiveChange, disabled = false }) {
  const [consent, setConsent] = useState(false);
  const [active, setActive] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('Camera stopped');
  const [sessionId, setSessionId] = useState('');
  const [recordingUrl, setRecordingUrl] = useState('');
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const streamRef = useRef(null);
  const recorderRef = useRef(null);
  const frameTimerRef = useRef(null);
  const frameBusyRef = useRef(false);
  const uploadChainRef = useRef(Promise.resolve());
  const uploadErrorRef = useRef('');
  const sequenceRef = useRef(0);
  const onEvidenceRef = useRef(onEvidence);

  onEvidenceRef.current = onEvidence;

  useEffect(() => {
    if (!sessionId) return undefined;
    let disposed = false;
    let cursor = 0;
    const poll = async () => {
      try {
        const response = await fetch(`${apiBaseUrl}/api/live-sessions/${sessionId}/events?after=${cursor}`);
        if (!response.ok) throw new Error(await getErrorMessage(response));
        const result = await response.json();
        if (disposed) return;
        result.events.forEach((event) => {
          cursor = Math.max(cursor, event.index);
          onEvidenceRef.current(event);
        });
        if (result.agent_error) setError(result.agent_error);
      } catch (requestError) {
        if (!disposed) setError(requestError.message || 'Could not receive live agent updates.');
      }
    };
    poll();
    const timer = window.setInterval(poll, 1500);
    return () => {
      disposed = true;
      window.clearInterval(timer);
    };
  }, [sessionId]);

  useEffect(() => () => {
    window.clearInterval(frameTimerRef.current);
    recorderRef.current?.stop();
    streamRef.current?.getTracks().forEach((track) => track.stop());
  }, []);

  const setCaptureActive = (value) => {
    setActive(value);
    onActiveChange(value);
  };

  const sendFrame = async (id) => {
    const video = videoRef.current;
    const canvas = canvasRef.current;
    if (!video || !canvas || video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA || frameBusyRef.current) return;
    frameBusyRef.current = true;
    try {
      const width = 640;
      const height = Math.max(1, Math.round(width * video.videoHeight / video.videoWidth));
      canvas.width = width;
      canvas.height = height;
      canvas.getContext('2d').drawImage(video, 0, 0, width, height);
      const frame = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.68));
      if (!frame) throw new Error('Could not encode the current camera frame.');
      const response = await fetch(
        `${apiBaseUrl}/api/live-sessions/${id}/frames?captured_at=${encodeURIComponent(new Date().toISOString())}`,
        { method: 'POST', headers: { 'Content-Type': 'image/jpeg' }, body: frame },
      );
      if (!response.ok) throw new Error(await getErrorMessage(response));
    } catch (requestError) {
      setError(requestError.message || 'Frame analysis request failed.');
    } finally {
      frameBusyRef.current = false;
    }
  };

  const startCapture = async () => {
    if (!consent) {
      setError('Confirm authorization and frame-sharing notice before starting capture.');
      return;
    }
    setBusy(true);
    setError('');
    setRecordingUrl('');
    uploadErrorRef.current = '';
    uploadChainRef.current = Promise.resolve();
    sequenceRef.current = 0;
    setStatus('Connecting to local agent…');
    let stream;
    let createdSession;
    try {
      if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
        throw new Error('This browser does not support camera capture. Use a current browser over localhost or HTTPS.');
      }
      setStatus('Checking local model connection…');
      let healthResponse;
      try {
        healthResponse = await fetch(`${apiBaseUrl}/api/health/agent`);
      } catch {
        throw new Error(
          `Cannot reach the local agent at ${apiBaseUrl}. Start the backend and local model first; camera permission is requested after this check succeeds.`,
        );
      }
      if (!healthResponse.ok) throw new Error(await getErrorMessage(healthResponse));
      const health = await healthResponse.json();
      stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: 'environment', width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      });
      const mimeType = ['video/webm;codecs=vp8', 'video/webm', 'video/mp4']
        .find((candidate) => MediaRecorder.isTypeSupported(candidate));
      if (!mimeType) throw new Error('This browser does not support WebM or MP4 video recording.');
      const sessionResponse = await fetch(`${apiBaseUrl}/api/live-sessions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mime_type: mimeType }),
      });
      if (!sessionResponse.ok) throw new Error(await getErrorMessage(sessionResponse));
      createdSession = await sessionResponse.json();
      streamRef.current = stream;
      setSessionId(createdSession.session_id);
      onSessionChange(createdSession.session_id);
      if (videoRef.current) {
        videoRef.current.srcObject = stream;
        await videoRef.current.play();
      }

      const recorder = new MediaRecorder(stream, { mimeType });
      recorderRef.current = recorder;
      recorder.ondataavailable = (event) => {
        if (!event.data.size) return;
        const sequence = sequenceRef.current++;
        uploadChainRef.current = uploadChainRef.current.then(async () => {
          const response = await fetch(
            `${apiBaseUrl}/api/live-sessions/${createdSession.session_id}/chunks?sequence=${sequence}`,
            { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: event.data },
          );
          if (!response.ok) throw new Error(await getErrorMessage(response));
        }).then(() => {
          setStatus('Recording locally · local model observing');
        }).catch((uploadError) => {
          uploadErrorRef.current = uploadError.message;
          setError(`Recording upload failed: ${uploadError.message}`);
          setStatus('Recording storage error');
        });
      };
      recorder.start(2000);
      frameTimerRef.current = window.setInterval(() => sendFrame(createdSession.session_id), 2000);
      setCaptureActive(true);
      setStatus(`Recording locally · ${health.model} observing`);
    } catch (captureError) {
      stream?.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
      if (createdSession) {
        try {
          await fetch(`${apiBaseUrl}/api/live-sessions/${createdSession.session_id}/stop`, { method: 'POST' });
        } catch (stopError) {
          console.error('Could not close the failed live session.', stopError);
        }
        setSessionId('');
      }
      setError(captureError.message || 'Could not start live capture.');
      setStatus('Camera stopped');
    } finally {
      setBusy(false);
    }
  };

  const stopCapture = async () => {
    if (!sessionId) return;
    setBusy(true);
    setError('');
    setStatus('Finishing recording upload…');
    window.clearInterval(frameTimerRef.current);
    const recorder = recorderRef.current;
    if (recorder?.state === 'recording') {
      await new Promise((resolve) => {
        recorder.addEventListener('stop', resolve, { once: true });
        recorder.stop();
      });
    }
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    await uploadChainRef.current;
    try {
      const response = await fetch(`${apiBaseUrl}/api/live-sessions/${sessionId}/stop`, { method: 'POST' });
      if (!response.ok) throw new Error(await getErrorMessage(response));
      const result = await response.json();
      if (result.recording_url) setRecordingUrl(`${apiBaseUrl}${result.recording_url}`);
      setStatus(uploadErrorRef.current
        ? 'Recording may be incomplete'
        : result.recording_saved
          ? 'Recording saved on this server'
          : 'No recording chunks were saved');
      if (uploadErrorRef.current) {
        setError(`Recording may be incomplete: ${uploadErrorRef.current}`);
      }
    } catch (stopError) {
      setError(stopError.message || 'Could not finalize the recording.');
      setStatus('Stop failed');
    } finally {
      setCaptureActive(false);
      setBusy(false);
      setSessionId('');
    }
  };

  return (
    <div className="live-capture">
      <div className={`live-video-wrap ${active ? '' : 'is-hidden'}`}>
        <video ref={videoRef} className="media-player live-video" autoPlay muted playsInline />
        <span className="live-indicator"><i /> LIVE</span>
        <span className="live-video-label">Video-only capture · sampled frames sent for review</span>
      </div>
      {!active && (
        <div className="live-camera-placeholder">
          <Camera size={22} />
          <strong>Live camera is stopped</strong>
          <span>Start capture to display, record, and analyze the camera feed together.</span>
          {recordingUrl && <a href={recordingUrl}>Download saved recording</a>}
        </div>
      )}
      <label className="capture-consent">
        <input type="checkbox" checked={consent} disabled={active || busy} onChange={(event) => setConsent(event.target.checked)} />
        <span>I am authorized to capture this synthetic test video. The recording is stored locally; sampled frames and chat questions are sent only to the configured loopback Ollama service. Microphone capture and patient data are not supported.</span>
      </label>
      <div className="capture-toolbar">
        <button className={active ? 'stop-capture-button' : 'start-capture-button'} disabled={busy || (!active && (!consent || disabled))} onClick={active ? stopCapture : startCapture}>
          {busy ? <LoaderCircle size={15} className="capture-spinner" /> : active ? <CircleStop size={15} /> : <Camera size={15} />}
          {busy ? 'Please wait…' : active ? 'Stop & save' : 'Start live capture'}
        </button>
        <span className={active ? 'capture-status is-live' : 'capture-status'}>{disabled && !active ? 'Stop the other capture before using the webcam.' : status}</span>
      </div>
      {error && <p className="capture-error" role="alert"><ShieldAlert size={14} />{error}</p>}
      <canvas ref={canvasRef} className="capture-canvas" aria-hidden="true" />
    </div>
  );
}

export default LiveCapture;
