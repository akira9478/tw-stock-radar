/* TW-Stock-Radar 3D Poe Divination (擲筊) Engine powered by Three.js
 * - Authentic procedurally sculpted crescent Moon Blocks (flat pale-wood face + glossy crimson lacquered dome)
 * - Parabolic toss, multi-bounce physics, non-overlapping floor scatter, and curved-belly wobble settle
 * - Real soft shadows, warm temple lighting, drag-to-tilt camera inspection, and optional Web Audio wood clack
 * - Lazy-loads Three.js from CDN (jsDelivr -> unpkg fallback) with clean Promise API
 */

(function () {
  const THREE_CDNS = [
    "https://cdn.jsdelivr.net/npm/three@0.147.0/build/three.min.js",
    "https://unpkg.com/three@0.147.0/build/three.min.js"
  ];

  let threeLoadPromise = null;

  function loadThree() {
    if (window.THREE) return Promise.resolve(window.THREE);
    if (threeLoadPromise) return threeLoadPromise;

    threeLoadPromise = new Promise(function (resolve, reject) {
      let idx = 0;
      function tryNext() {
        if (idx >= THREE_CDNS.length) {
          threeLoadPromise = null;
          reject(new Error("Three.js CDN unreachable"));
          return;
        }
        const script = document.createElement("script");
        script.src = THREE_CDNS[idx++];
        script.async = true;
        script.onload = function () {
          if (window.THREE) resolve(window.THREE);
          else tryNext();
        };
        script.onerror = function () {
          script.remove();
          tryNext();
        };
        document.head.appendChild(script);
      }
      tryNext();
    });
    return threeLoadPromise;
  }

  // ---------------------------------------------------------------------------
  // Subtle Wooden Clack Sound via Web Audio API (zero external audio files)
  // ---------------------------------------------------------------------------
  let audioCtx = null;
  let soundMuted = false;

  function playWoodClack(intensity) {
    if (soundMuted) return;
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return;
      if (!audioCtx) audioCtx = new AC();
      if (audioCtx.state === "suspended") audioCtx.resume();

      const now = audioCtx.currentTime;
      const gainVal = Math.max(0.03, Math.min(0.28, (intensity || 0.7) * 0.24));

      // Resonant hollow wood body thump + crisp lacquer tap
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      const filter = audioCtx.createBiquadFilter();
      filter.type = "bandpass";
      filter.frequency.setValueAtTime(620 + Math.random() * 240, now);
      filter.Q.setValueAtTime(4.2, now);

      osc.type = "triangle";
      osc.frequency.setValueAtTime(460 + Math.random() * 140, now);
      osc.frequency.exponentialRampToValueAtTime(170, now + 0.065);

      gain.gain.setValueAtTime(gainVal, now);
      gain.gain.exponentialRampToValueAtTime(0.0008, now + 0.085);

      osc.connect(filter);
      filter.connect(gain);
      gain.connect(audioCtx.destination);
      osc.start(now);
      osc.stop(now + 0.09);
    } catch (e) {
      // Ignore audio errors silently
    }
  }

  // ---------------------------------------------------------------------------
  // Procedural Textures (Crimson Lacquer & Natural Pale Wood Grain)
  // ---------------------------------------------------------------------------
  function createWoodTexture(THREE, baseHex, grainHex, glossNoise) {
    const cv = document.createElement("canvas");
    cv.width = 256;
    cv.height = 256;
    const ctx = cv.getContext("2d");

    ctx.fillStyle = baseHex;
    ctx.fillRect(0, 0, 256, 256);

    // Subtle organic wood fibers
    ctx.strokeStyle = grainHex;
    for (let i = 0; i < 65; i++) {
      ctx.globalAlpha = 0.06 + Math.random() * (glossNoise || 0.08);
      ctx.lineWidth = 0.8 + Math.random() * 1.8;
      ctx.beginPath();
      const y0 = Math.random() * 256;
      ctx.moveTo(0, y0);
      ctx.bezierCurveTo(
        85, y0 + (Math.random() - 0.5) * 14,
        170, y0 + (Math.random() - 0.5) * 14,
        256, y0 + (Math.random() - 0.5) * 8
      );
      ctx.stroke();
    }
    ctx.globalAlpha = 1.0;

    const tex = new THREE.CanvasTexture(cv);
    tex.wrapS = THREE.RepeatWrapping;
    tex.wrapT = THREE.RepeatWrapping;
    return tex;
  }

  function createFloorTexture(THREE) {
    const cv = document.createElement("canvas");
    cv.width = 512;
    cv.height = 512;
    const ctx = cv.getContext("2d");

    // Warm dark temple stone radial gradient
    const g = ctx.createRadialGradient(256, 256, 20, 256, 256, 256);
    g.addColorStop(0, "#2b2522");
    g.addColorStop(0.62, "#1c1917");
    g.addColorStop(1, "#110f0e");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, 512, 512);

    // Subtle stone speckles
    for (let i = 0; i < 900; i++) {
      ctx.fillStyle = Math.random() > 0.5 ? "rgba(255,245,230,0.035)" : "rgba(0,0,0,0.08)";
      ctx.fillRect(Math.random() * 512, Math.random() * 512, 2, 2);
    }

    // Subtle carved temple gold compass rings
    ctx.strokeStyle = "rgba(217, 179, 108, 0.24)";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(256, 256, 178, 0, Math.PI * 2);
    ctx.stroke();

    ctx.strokeStyle = "rgba(217, 179, 108, 0.12)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(256, 256, 190, 0, Math.PI * 2);
    ctx.stroke();

    return new THREE.CanvasTexture(cv);
  }

  // ---------------------------------------------------------------------------
  // Authentic 3D Crescent Moon Block (筊杯) Geometry
  // ---------------------------------------------------------------------------
  function buildMoonBlockGroup(THREE, domeMat, flatMat, rimMat) {
    const segU = 36;
    const segV = 18;
    const halfLen = 1.24;
    const maxWidth = 0.43;
    const maxHeight = 0.45;
    const arcBend = 0.34;

    function evalPoint(u, v) {
      const u2 = Math.min(0.9999, u * u);
      const v2 = Math.min(0.9999, v * v);
      const spineZ = arcBend * (1.0 - u2) - arcBend * 0.42;
      const w = maxWidth * Math.pow(1.0 - u2, 0.72);
      const x = halfLen * u;
      const z = spineZ + v * w;
      const domeY = maxHeight * Math.pow((1.0 - u2) * (1.0 - v2), 0.54);
      return { x: x, z: z, y: domeY };
    }

    // 1. Curved crimson lacquered dome surface (top: y >= 0)
    const domePos = [];
    const domeUv = [];
    const domeIdx = [];

    for (let iu = 0; iu <= segU; iu++) {
      const u = -1 + (2 * iu) / segU;
      for (let iv = 0; iv <= segV; iv++) {
        const v = -1 + (2 * iv) / segV;
        const p = evalPoint(u, v);
        domePos.push(p.x, p.y, p.z);
        domeUv.push(iu / segU, iv / segV);
      }
    }
    const stride = segV + 1;
    for (let iu = 0; iu < segU; iu++) {
      for (let iv = 0; iv < segV; iv++) {
        const a = iu * stride + iv;
        const b = (iu + 1) * stride + iv;
        const c = (iu + 1) * stride + (iv + 1);
        const d = iu * stride + (iv + 1);
        domeIdx.push(a, d, b);
        domeIdx.push(b, d, c);
      }
    }

    const domeGeo = new THREE.BufferGeometry();
    domeGeo.setAttribute("position", new THREE.Float32BufferAttribute(domePos, 3));
    domeGeo.setAttribute("uv", new THREE.Float32BufferAttribute(domeUv, 2));
    domeGeo.setIndex(domeIdx);
    domeGeo.computeVertexNormals();

    // 2. Flat pale-wood face (bottom: y = 0, facing -Y)
    const flatPos = [];
    const flatUv = [];
    const flatIdx = [];

    for (let iu = 0; iu <= segU; iu++) {
      const u = -1 + (2 * iu) / segU;
      for (let iv = 0; iv <= segV; iv++) {
        const v = -1 + (2 * iv) / segV;
        const p = evalPoint(u, v);
        flatPos.push(p.x, 0.0, p.z);
        flatUv.push(iu / segU, iv / segV);
      }
    }
    for (let iu = 0; iu < segU; iu++) {
      for (let iv = 0; iv < segV; iv++) {
        const a = iu * stride + iv;
        const b = (iu + 1) * stride + iv;
        const c = (iu + 1) * stride + (iv + 1);
        const d = iu * stride + (iv + 1);
        // Reverse winding so normal faces downward (-Y)
        flatIdx.push(a, b, d);
        flatIdx.push(b, c, d);
      }
    }

    const flatGeo = new THREE.BufferGeometry();
    flatGeo.setAttribute("position", new THREE.Float32BufferAttribute(flatPos, 3));
    flatGeo.setAttribute("uv", new THREE.Float32BufferAttribute(flatUv, 2));
    flatGeo.setIndex(flatIdx);
    flatGeo.computeVertexNormals();

    // 3. Subtle dark-red lacquer bevel trim around the flat wood edge so flat face pops cleanly
    const rimGeo = flatGeo.clone();
    rimGeo.scale(1.005, 1.0, 1.005);

    const group = new THREE.Group();
    const domeMesh = new THREE.Mesh(domeGeo, domeMat);
    domeMesh.castShadow = true;
    domeMesh.receiveShadow = true;

    const flatMesh = new THREE.Mesh(flatGeo, flatMat);
    flatMesh.position.y = -0.002;
    flatMesh.castShadow = true;
    flatMesh.receiveShadow = true;

    const rimMesh = new THREE.Mesh(rimGeo, rimMat);
    rimMesh.position.y = 0.001;

    group.add(domeMesh);
    group.add(flatMesh);
    group.add(rimMesh);

    // Center pivot slightly inside mass center (y = 0.16) so spinning looks natural
    domeMesh.position.y -= 0.16;
    flatMesh.position.y -= 0.16;
    rimMesh.position.y -= 0.16;

    return group;
  }

  // ---------------------------------------------------------------------------
  // Persistent 3D Stage Controller
  // ---------------------------------------------------------------------------
  let state = null;

  function ensureStage(container) {
    return loadThree().then(function (THREE) {
      if (state && state.container === container) {
        resizeStage();
        return state;
      }

      container.innerHTML = "";
      const w = Math.max(300, container.clientWidth || 440);
      const h = Math.max(210, container.clientHeight || 235);

      const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      renderer.setSize(w, h);
      renderer.shadowMap.enabled = true;
      renderer.shadowMap.type = THREE.PCFSoftShadowMap;
      renderer.toneMapping = THREE.ACESFilmicToneMapping;
      renderer.toneMappingExposure = 1.12;
      container.appendChild(renderer.domElement);

      const scene = new THREE.Scene();

      const camera = new THREE.PerspectiveCamera(36, w / h, 0.1, 50);
      const baseCamPos = { theta: 0, phi: 0.96, radius: 7.4 };
      function updateCamera() {
        const r = baseCamPos.radius;
        camera.position.set(
          Math.sin(baseCamPos.theta) * Math.sin(baseCamPos.phi) * r,
          Math.cos(baseCamPos.phi) * r,
          Math.cos(baseCamPos.theta) * Math.sin(baseCamPos.phi) * r
        );
        camera.lookAt(0, 0.15, 0);
      }
      updateCamera();

      // Temple warm lighting
      const hemi = new THREE.HemisphereLight(0xfff5e4, 0x261f1d, 0.92);
      scene.add(hemi);

      const keyLight = new THREE.DirectionalLight(0xfff1dc, 1.45);
      keyLight.position.set(3.2, 7.2, 4.2);
      keyLight.castShadow = true;
      keyLight.shadow.mapSize.width = 1024;
      keyLight.shadow.mapSize.height = 1024;
      keyLight.shadow.camera.near = 1;
      keyLight.shadow.camera.far = 20;
      keyLight.shadow.camera.left = -4.2;
      keyLight.shadow.camera.right = 4.2;
      keyLight.shadow.camera.top = 4.2;
      keyLight.shadow.camera.bottom = -4.2;
      keyLight.shadow.bias = -0.0008;
      scene.add(keyLight);

      const rimLight = new THREE.DirectionalLight(0xfbbf24, 0.55);
      rimLight.position.set(-4.5, 3.2, -3.5);
      scene.add(rimLight);

      // Floor disc
      const floorTex = createFloorTexture(THREE);
      const floorGeo = new THREE.CircleGeometry(4.4, 64);
      const floorMat = new THREE.MeshStandardMaterial({
        map: floorTex,
        roughness: 0.82,
        metalness: 0.05
      });
      const floor = new THREE.Mesh(floorGeo, floorMat);
      floor.rotation.x = -Math.PI / 2;
      floor.receiveShadow = true;
      scene.add(floor);

      // Materials for Moon Blocks
      const crimsonTex = createWoodTexture(THREE, "#b91c1c", "#450a0a", 0.10);
      const paleWoodTex = createWoodTexture(THREE, "#f3dfc1", "#b08968", 0.12);

      const domeMat = new THREE.MeshStandardMaterial({
        map: crimsonTex,
        color: 0xdc2626,
        roughness: 0.24,
        metalness: 0.08
      });
      const flatMat = new THREE.MeshStandardMaterial({
        map: paleWoodTex,
        color: 0xfef3dc,
        roughness: 0.58,
        metalness: 0.02
      });
      const rimMat = new THREE.MeshStandardMaterial({
        color: 0x7f1d1d,
        roughness: 0.4,
        metalness: 0.05
      });

      const block1 = buildMoonBlockGroup(THREE, domeMat, flatMat, rimMat);
      const block2 = buildMoonBlockGroup(THREE, domeMat, flatMat, rimMat);
      scene.add(block1);
      scene.add(block2);

      // Drag-to-orbit camera interaction
      let dragging = false;
      let lastX = 0, lastY = 0;
      const dom = renderer.domElement;
      dom.style.cursor = "grab";
      dom.addEventListener("pointerdown", function (e) {
        dragging = true;
        lastX = e.clientX;
        lastY = e.clientY;
        dom.style.cursor = "grabbing";
      });
      window.addEventListener("pointermove", function (e) {
        if (!dragging || !state) return;
        const dx = e.clientX - lastX;
        const dy = e.clientY - lastY;
        lastX = e.clientX;
        lastY = e.clientY;
        baseCamPos.theta -= dx * 0.008;
        baseCamPos.phi = Math.max(0.32, Math.min(1.32, baseCamPos.phi - dy * 0.006));
        updateCamera();
        if (!state.animating) renderer.render(scene, camera);
      });
      window.addEventListener("pointerup", function () {
        if (!dragging) return;
        dragging = false;
        dom.style.cursor = "grab";
      });

      state = {
        THREE: THREE,
        container: container,
        renderer: renderer,
        scene: scene,
        camera: camera,
        baseCamPos: baseCamPos,
        updateCamera: updateCamera,
        blocks: [block1, block2],
        animating: false,
        rafId: 0
      };

      return state;
    });
  }

  function resizeStage() {
    if (!state || !state.container) return;
    const w = Math.max(300, state.container.clientWidth || 440);
    const h = Math.max(210, state.container.clientHeight || 235);
    state.camera.aspect = w / h;
    state.camera.updateProjectionMatrix();
    state.renderer.setSize(w, h);
    state.renderer.render(state.scene, state.camera);
  }

  // Piecewise bounce curve: returns height >= 0 for t in [0, 1]
  // Segment 1 [0..0.58]: main high arc
  // Segment 2 [0.58..0.82]: first bounce
  // Segment 3 [0.82..0.95]: small second tap
  // Segment 4 [0.95..1.00]: settled on floor
  function bounceHeight(t, peakH) {
    if (t <= 0) return 0.9;
    if (t < 0.58) {
      const u = t / 0.58;
      // Start at y=1.0, rise to peakH, drop to 0
      return Math.max(0, (1 - u) * 0.85 + Math.sin(u * Math.PI) * peakH * (1 - u * 0.25));
    }
    if (t < 0.82) {
      const u = (t - 0.58) / 0.24;
      return Math.sin(u * Math.PI) * (peakH * 0.24);
    }
    if (t < 0.95) {
      const u = (t - 0.82) / 0.13;
      return Math.sin(u * Math.PI) * (peakH * 0.065);
    }
    return 0;
  }

  function easeOutCubic(t) {
    return 1 - Math.pow(1 - Math.min(1, Math.max(0, t)), 3);
  }

  function toss(container, face1, face2, onSettled) {
    return ensureStage(container).then(function (st) {
      if (st.rafId) cancelAnimationFrame(st.rafId);

      // Reset camera gently toward classic overhead-angled view
      st.baseCamPos.theta = 0;
      st.baseCamPos.phi = 0.88;
      st.updateCamera();

      // Guarantee clean non-overlapping landing positions
      const sideSign = Math.random() < 0.5 ? 1 : -1;
      const specs = [face1, face2].map(function (face, idx) {
        const isFlatUp = face === "flat"; // flat pale-wood UP -> rotX = PI; crimson dome UP -> rotX = 0
        const xEnd = (idx === 0 ? -1.18 : 1.18) * sideSign + (Math.random() - 0.5) * 0.35;
        const zEnd = (idx === 0 ? -0.25 : 0.30) + (Math.random() - 0.5) * 0.55;
        const restY = isFlatUp ? 0.29 : 0.16; // Resting center-of-mass height
        const targetRotX = (isFlatUp ? Math.PI : 0) + (Math.floor(2 + Math.random() * 2) * Math.PI * 2);
        const targetRotY = (Math.random() - 0.5) * 1.4 + (idx === 0 ? -0.45 : 0.45);
        const targetRotZ = (Math.random() - 0.5) * 0.08; // Slight natural resting tilt on curved belly if flatUp

        return {
          block: st.blocks[idx],
          face: face,
          isFlatUp: isFlatUp,
          delay: idx * 0.06,
          duration: 1.08 + idx * 0.09,
          peakH: 2.35 + Math.random() * 0.45,
          xStart: (idx === 0 ? -0.32 : 0.32),
          zStart: 1.75,
          xEnd: xEnd,
          zEnd: zEnd,
          restY: restY,
          rotXStart: Math.random() * Math.PI,
          rotYStart: Math.random() * Math.PI,
          rotZStart: (Math.random() - 0.5) * 2.5,
          targetRotX: targetRotX,
          targetRotY: targetRotY,
          targetRotZ: isFlatUp ? targetRotZ : 0,
          hit1Played: false,
          hit2Played: false
        };
      });

      st.animating = true;
      const startTime = performance.now();
      let settledCalled = false;

      function frame(now) {
        const elapsed = (now - startTime) / 1000;
        let allDone = true;

        specs.forEach(function (sp) {
          const local = elapsed - sp.delay;
          const t = Math.max(0, Math.min(1, local / sp.duration));
          if (local < sp.duration + 0.35) allDone = false;

          // Trigger wooden clack sounds on 1st & 2nd floor impact
          if (!sp.hit1Played && t >= 0.58) {
            sp.hit1Played = true;
            playWoodClack(0.95);
          }
          if (!sp.hit2Played && t >= 0.82) {
            sp.hit2Played = true;
            playWoodClack(0.45);
          }

          const moveE = easeOutCubic(Math.min(1, t / 0.92));
          const rotE = easeOutCubic(Math.min(1, t / 0.94));
          const h = bounceHeight(t, sp.peakH);

          sp.block.position.x = sp.xStart + (sp.xEnd - sp.xStart) * moveE;
          sp.block.position.z = sp.zStart + (sp.zEnd - sp.zStart) * moveE;
          sp.block.position.y = sp.restY + h;

          // Gentle wobble after hitting floor (extra authentic for flat-up rocking on curved dome)
          let wobbleX = 0;
          let wobbleZ = 0;
          if (t > 0.82) {
            const wt = (elapsed - sp.delay - sp.duration * 0.82);
            const decay = Math.exp(-wt * 5.2);
            const amp = sp.isFlatUp ? 0.16 : 0.045;
            wobbleX = Math.sin(wt * 22) * amp * decay;
            wobbleZ = Math.cos(wt * 18) * (amp * 0.7) * decay;
          }

          sp.block.rotation.x = sp.rotXStart + (sp.targetRotX - sp.rotXStart) * rotE + wobbleX;
          sp.block.rotation.y = sp.rotYStart + (sp.targetRotY - sp.rotYStart) * rotE;
          sp.block.rotation.z = sp.rotZStart + (sp.targetRotZ - sp.rotZStart) * rotE + wobbleZ;
        });

        st.renderer.render(st.scene, st.camera);

        if (!settledCalled && elapsed >= 1.08) {
          settledCalled = true;
          if (typeof onSettled === "function") onSettled();
        }

        if (!allDone) {
          st.rafId = requestAnimationFrame(frame);
        } else {
          st.animating = false;
          st.rafId = 0;
        }
      }

      st.rafId = requestAnimationFrame(frame);
    });
  }

  window.addEventListener("resize", function () {
    if (state) resizeStage();
  });

  window.RadarPoe3D = {
    toss: toss,
    resize: resizeStage,
    setMuted: function (m) { soundMuted = Boolean(m); },
    isMuted: function () { return soundMuted; }
  };
})();
