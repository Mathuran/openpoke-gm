/* The avatar rig: a LEGO-style minifigure scene (three.js r128), poses from keyframes, and the face.
 *
 * Used only by bake.mjs, in headless Chromium, to render the sprite sheets in web/public/avatar/.
 * It is not part of the app bundle. Poses are plain numbers (the NUM channels) and a few enums, so an
 * animation is data (animations.json), never code. To add a channel, add it to NUM and to applyPose.
 */
(function () {
  'use strict';
  var FPS = 12,
    FRAME = 256,
    RS = 384,
    BASE_YAW = -0.3;
  var STATES = ['idle', 'thinking', 'searching', 'reading', 'writing', 'success', 'error'];
  var PROPSET = {
    idle: [],
    thinking: ['thought'],
    searching: ['binoculars'],
    reading: ['book'],
    writing: ['typing', 'laptop'],
    success: ['check', 'sparkles'],
    error: ['question', 'sweat'],
  };
  var NUM = {
    bodyY: [-0.2, 1.2, 0],
    bodyX: [-0.5, 0.5, 0],
    bodyYaw: [-40, 40, 0],
    bodyRoll: [-14, 14, 0],
    squash: [0.8, 1.2, 1],
    headRoll: [-22, 22, 0],
    headNod: [-25, 25, 0],
    headYaw: [-40, 40, 0],
    lFwd: [-30, 170, 0],
    lOut: [-30, 170, 4],
    rFwd: [-30, 170, 0],
    rOut: [-30, 170, 4],
    lLeg: [-45, 45, 0],
    rLeg: [-45, 45, 0],
    eyeX: [-1, 1, 0],
    eyeY: [-1, 1, 0],
    blink: [0, 1, 0],
  };
  var ENUM = {
    eyes: ['open', 'happy', 'confused'],
    brow: ['neutral', 'up', 'conf', 'focus'],
    mouth: ['smile', 'flat', 'o', 'write', 'grin', 'wavy'],
  };
  var clamp = function (v, a, b) {
    return Math.min(b, Math.max(a, v));
  };

  function normKeys(rawKeys, warn, label) {
    var ks = (Array.isArray(rawKeys) ? rawKeys : [])
      .filter(function (k) {
        return k && isFinite(Number(k.t));
      })
      .map(function (k) {
        return Object.assign({}, k, { t: clamp(Number(k.t), 0, 1) });
      });
    ks.sort(function (a, b) {
      return a.t - b.t;
    });
    var out = [],
      prev = null;
    ks.forEach(function (raw) {
      var k = { t: raw.t };
      Object.keys(NUM).forEach(function (p) {
        var v = raw[p];
        if (v === undefined || v === null || !isFinite(Number(v))) {
          k[p] = prev ? prev[p] : NUM[p][2];
          return;
        }
        var c = clamp(Number(v), NUM[p][0], NUM[p][1]);
        if (c !== Number(v)) warn.push(label + '.' + p + ' clamped');
        k[p] = c;
      });
      Object.keys(ENUM).forEach(function (p) {
        if (ENUM[p].indexOf(raw[p]) >= 0) k[p] = raw[p];
        else {
          if (raw[p] !== undefined) warn.push(label + '.' + p + ' unknown');
          k[p] = prev ? prev[p] : ENUM[p][0];
        }
      });
      out.push(k);
      prev = k;
    });
    if (out.length < 2) return null;
    if (out[0].t > 0) out.unshift(Object.assign({}, out[out.length - 1], { t: 0 }));
    var last = out[out.length - 1];
    if (last.t < 1) out.push(Object.assign({}, out[0], { t: 1 }));
    return out;
  }
  function normalizeSpec(arr, BASELINE) {
    var warn = [],
      spec = {},
      base = {};
    BASELINE.forEach(function (b) {
      base[b.state] = b;
    });
    var by = {};
    (Array.isArray(arr) ? arr : []).forEach(function (s) {
      if (s && STATES.indexOf(s.state) >= 0) by[s.state] = s;
    });
    STATES.forEach(function (st) {
      var s = by[st],
        keys = s ? normKeys(s.keys, warn, st) : null;
      if (!keys) {
        warn.push(st + ' missing, baseline used');
        spec[st] = { seconds: base[st].seconds, poster: base[st].poster, keys: normKeys(base[st].keys, [], st) };
        return;
      }
      var sec = clamp(Number(s.seconds) || base[st].seconds, 1, 3.6);
      spec[st] = {
        seconds: sec,
        poster: clamp(isFinite(Number(s.poster)) ? Number(s.poster) : base[st].poster, 0, 0.99),
        keys: keys,
      };
    });
    return { spec: spec, warnings: warn };
  }
  function sampleKeys(ks, t) {
    var i = 0;
    while (i < ks.length - 2 && t > ks[i + 1].t) i++;
    var a = ks[i],
      b = ks[i + 1],
      span = Math.max(1e-6, b.t - a.t),
      u = clamp((t - a.t) / span, 0, 1),
      e = u * u * (3 - 2 * u),
      P = {};
    Object.keys(NUM).forEach(function (p) {
      P[p] = a[p] + (b[p] - a[p]) * e;
    });
    Object.keys(ENUM).forEach(function (p) {
      P[p] = a[p];
    });
    return P;
  }

  /* ---------------- the 3D rig (three.js r128, used only while baking) ---------------- */
  function drawFace(g, P) {
    g.clearRect(0, 0, 256, 256);
    g.save();
    g.scale(256 / 44, 256 / 44);
    g.translate(-38, -16);
    g.lineCap = 'round';
    g.lineJoin = 'round';
    function circ(x, y, r, fill) {
      g.beginPath();
      g.arc(x, y, r, 0, 6.2832);
      g.fillStyle = fill;
      g.fill();
    }
    circ(44.5, 44, 3.2, 'rgba(255,138,122,.5)');
    circ(75.5, 44, 3.2, 'rgba(255,138,122,.5)');
    if (P.eyes === 'happy') {
      g.strokeStyle = '#2a1c0a';
      g.lineWidth = 2.8;
      g.stroke(new Path2D('M45 37Q51 29 57 37'));
      g.stroke(new Path2D('M63 37Q69 29 75 37'));
    } else {
      [
        [51, 1],
        [69, P.eyes === 'confused' ? 0.7 : 1],
      ].forEach(function (e) {
        var cx = e[0],
          sc = e[1],
          ry = 7 * sc * (1 - 0.92 * P.blink),
          rx = 6 * sc;
        g.save();
        g.beginPath();
        g.ellipse(cx, 35, rx, Math.max(0.4, ry), 0, 0, 6.2832);
        g.fillStyle = '#fff';
        g.fill();
        g.lineWidth = 1.2;
        g.strokeStyle = '#3a2a10';
        g.stroke();
        g.clip();
        if (P.blink < 0.85) {
          var px = cx + P.eyeX * 2.4 * sc,
            py = 36 - P.eyeY * 2.8 * sc;
          circ(px, py, 3.3 * sc, '#2a1c0a');
          circ(px + 1.2 * sc, py - 1.4 * sc, 1.1 * sc, '#fff');
        }
        g.restore();
      });
    }
    var B = {
      neutral: ['M44.5 25.5Q51 22.5 57 25.5', 'M63 25.5Q69 22.5 75.5 25.5'],
      up: ['M44 22Q50 18 57 21', 'M63 21Q70 17 76 21'],
      conf: ['M44 21Q50 18 57 23', 'M63 24Q70 26 76 29'],
      focus: ['M44.5 24Q51 26 57 28', 'M63 28Q69 26 75.5 24'],
    }[P.brow];
    g.strokeStyle = '#3a2410';
    g.lineWidth = 2.8;
    g.stroke(new Path2D(B[0]));
    g.stroke(new Path2D(B[1]));
    g.strokeStyle = '#5b2a14';
    g.lineWidth = 2.6;
    if (P.mouth === 'smile') g.stroke(new Path2D('M49 46Q60 55 71 46'));
    else if (P.mouth === 'flat') g.stroke(new Path2D('M54 49Q60 47 66 50'));
    else if (P.mouth === 'o') {
      g.beginPath();
      g.ellipse(60, 49, 2.8, 3.3, 0, 0, 6.2832);
      g.fillStyle = '#5b2a14';
      g.fill();
    } else if (P.mouth === 'write') {
      g.stroke(new Path2D('M53 47Q60 50 67 47'));
      circ(64, 50, 2.6, '#ff7a8a');
    } else if (P.mouth === 'grin') {
      g.fillStyle = '#5b2a14';
      g.fill(new Path2D('M46 44Q60 61 74 44Z'));
      g.stroke(new Path2D('M46 44Q60 61 74 44Z'));
      g.beginPath();
      g.ellipse(60, 51, 5.5, 3, 0, 0, 6.2832);
      g.fillStyle = '#ff7a8a';
      g.fill();
    } else g.stroke(new Path2D('M49 49Q53 45 57 49T65 49T71 48'));
    g.restore();
  }
  function decal(w, h, draw) {
    var c = document.createElement('canvas');
    c.width = w;
    c.height = h;
    var g = c.getContext('2d');
    draw(g, w, h);
    var t = new THREE.CanvasTexture(c);
    t.encoding = THREE.sRGBEncoding;
    t.anisotropy = 4;
    return t;
  }

  function buildRig(renderer) {
    var T = THREE,
      scene = new T.Scene(),
      rig = { props: {} };
    function lin(h) {
      return new T.Color(h).convertSRGBToLinear();
    }
    function mat(color, o) {
      var m = new T.MeshPhysicalMaterial(
        Object.assign(
          {
            color: lin(color),
            roughness: 0.3,
            metalness: 0,
            clearcoat: 0.6,
            clearcoatRoughness: 0.2,
            envMapIntensity: 0.85,
          },
          o || {},
        ),
      );
      return m;
    }
    function shadowed(m) {
      m.castShadow = true;
      return m;
    }
    function rbox(w, h, d, r, b, material) {
      var w2 = w - 2 * b,
        h2 = h - 2 * b,
        x = -w2 / 2,
        y = -h2 / 2,
        s = new T.Shape(),
        PI = Math.PI;
      s.moveTo(x + r, y);
      s.lineTo(x + w2 - r, y);
      s.absarc(x + w2 - r, y + r, r, -PI / 2, 0);
      s.lineTo(x + w2, y + h2 - r);
      s.absarc(x + w2 - r, y + h2 - r, r, 0, PI / 2);
      s.lineTo(x + r, y + h2);
      s.absarc(x + r, y + h2 - r, r, PI / 2, PI);
      s.lineTo(x, y + r);
      s.absarc(x + r, y + r, r, PI, PI * 1.5);
      var depth = d - 2 * b,
        g = new T.ExtrudeGeometry(s, {
          depth: depth,
          bevelEnabled: true,
          bevelThickness: b,
          bevelSize: b,
          bevelSegments: 3,
          curveSegments: 6,
        });
      g.translate(0, 0, -depth / 2);
      return shadowed(new T.Mesh(g, material));
    }
    var YEL = mat(0xffc90a),
      YEL2 = mat(0xe8ab00),
      SHIRT = mat(0x2d8ffd),
      NAVY = mat(0x25427d),
      NAVY2 = mat(0x1d3566),
      WHITE = mat(0xffffff, { roughness: 0.45 }),
      RED = mat(0xe8553d),
      GREEN = mat(0x2fbf6b),
      RED2 = mat(0xe0483e),
      GREY = mat(0xc5cdd9, { roughness: 0.35 }),
      DARK = mat(0x3a4a63);

    // studio environment: gradient dome plus two soft boxes, turned into a reflection map
    var env = new T.Scene(),
      dome = new T.SphereGeometry(30, 32, 16),
      cols = [],
      pos = dome.attributes.position;
    for (var i = 0; i < pos.count; i++) {
      var yy = pos.getY(i) / 30;
      cols.push(0.22 + 0.22 * yy, 0.28 + 0.24 * yy, 0.4 + 0.2 * yy);
    }
    dome.setAttribute('color', new T.Float32BufferAttribute(cols, 3));
    env.add(new T.Mesh(dome, new T.MeshBasicMaterial({ side: T.BackSide, vertexColors: true })));
    [
      [-9, 9, 12, 7, 5, 3.2],
      [11, 5, -7, 6, 6, 2],
      [0, 14, 2, 10, 4, 1.6],
    ].forEach(function (b) {
      var p = new T.Mesh(
        new T.PlaneGeometry(b[3], b[4]),
        new T.MeshBasicMaterial({ color: new T.Color(b[5], b[5], b[5]), side: T.DoubleSide }),
      );
      p.position.set(b[0], b[1], b[2]);
      p.lookAt(0, 2, 0);
      env.add(p);
    });
    var pm = new T.PMREMGenerator(renderer);
    scene.environment = pm.fromScene(env, 0.03).texture;
    pm.dispose();
    var key = new T.DirectionalLight(0xfff1dc, 2.1);
    key.position.set(4, 9, 8);
    key.castShadow = true;
    key.shadow.mapSize.set(1024, 1024);
    var sc = key.shadow.camera;
    sc.left = -5;
    sc.right = 5;
    sc.top = 6;
    sc.bottom = -3;
    sc.near = 1;
    sc.far = 30;
    key.shadow.bias = -0.0004;
    key.shadow.radius = 4;
    scene.add(key);
    var rim = new T.DirectionalLight(0x9cc8ff, 1.1);
    rim.position.set(-6, 5, -6);
    scene.add(rim);
    scene.add(new T.HemisphereLight(0xcfe6ff, 0x8899bb, 0.35));
    var ground = new T.Mesh(new T.PlaneGeometry(14, 14), new T.ShadowMaterial({ opacity: 0.28 }));
    ground.rotation.x = -Math.PI / 2;
    ground.receiveShadow = true;
    scene.add(ground);
    var cam = new T.PerspectiveCamera(29.5, 1, 0.1, 100);
    cam.position.set(0, 2.9, 12.5);
    cam.lookAt(0, 2.45, 0);

    var fig = new T.Group(),
      body = new T.Group(),
      fx = new T.Group();
    scene.add(fig, fx);
    fig.add(body);
    // legs, hips, torso
    var legL = new T.Group(),
      legR = new T.Group();
    legL.position.set(-0.43, 1.1, 0);
    legR.position.set(0.43, 1.1, 0);
    var lg = rbox(0.82, 1.05, 0.78, 0.12, 0.06, NAVY);
    lg.position.y = -0.55;
    var rg = rbox(0.82, 1.05, 0.78, 0.12, 0.06, NAVY);
    rg.position.y = -0.55;
    legL.add(lg);
    legR.add(rg);
    var hips = rbox(1.85, 0.32, 0.85, 0.1, 0.05, NAVY2);
    hips.position.set(0, 1.22, 0);
    body.add(legL, legR, hips);
    rig.legL = legL;
    rig.legR = legR;
    var ts = new T.Shape();
    ts.moveTo(-0.9, -0.55);
    ts.lineTo(0.9, -0.55);
    ts.lineTo(0.76, 0.55);
    ts.lineTo(-0.76, 0.55);
    ts.closePath();
    var tg = new T.ExtrudeGeometry(ts, {
      depth: 0.66,
      bevelEnabled: true,
      bevelThickness: 0.08,
      bevelSize: 0.08,
      bevelSegments: 4,
    });
    tg.translate(0, 0, -0.33);
    var torso = shadowed(new T.Mesh(tg, SHIRT));
    torso.position.set(0, 2.0, 0);
    body.add(torso);
    var palm = new T.Mesh(
      new T.PlaneGeometry(0.95, 0.95),
      new T.MeshStandardMaterial({
        map: decal(256, 256, function (g) {
          g.lineCap = 'round';
          g.strokeStyle = '#8a5a2b';
          g.lineWidth = 22;
          g.beginPath();
          g.moveTo(128, 232);
          g.quadraticCurveTo(150, 170, 120, 110);
          g.stroke();
          g.fillStyle = '#5bd96b';
          [
            ['M120 110Q60 66 22 112Q70 92 120 110Z'],
            ['M120 110Q182 66 226 112Q176 92 120 110Z'],
            ['M120 110Q96 40 150 14Q150 70 120 110Z'],
          ].forEach(function (p) {
            g.fill(new Path2D(p[0]));
          });
        }),
        transparent: true,
        roughness: 0.35,
      }),
    );
    palm.position.set(0, 2.0, 0.46);
    body.add(palm);
    var neck = rbox(0.44, 0.22, 0.44, 0.08, 0.04, YEL2);
    neck.position.set(0, 2.68, 0);
    body.add(neck);

    // head group pivots at the neck
    var head = new T.Group();
    head.position.set(0, 2.72, 0);
    head.rotation.order = 'YXZ';
    body.add(head);
    var skull = shadowed(new T.Mesh(new T.CylinderGeometry(0.6, 0.62, 1.1, 48), YEL));
    skull.position.y = 0.55;
    head.add(skull);
    var faceCanvas = document.createElement('canvas');
    faceCanvas.width = faceCanvas.height = 256;
    var faceTex = new T.CanvasTexture(faceCanvas);
    faceTex.encoding = T.sRGBEncoding;
    faceTex.anisotropy = 4;
    var face = new T.Mesh(
      new T.CylinderGeometry(0.623, 0.643, 1.0, 40, 1, true, -0.93, 1.86),
      new T.MeshStandardMaterial({
        map: faceTex,
        transparent: true,
        roughness: 0.32,
        polygonOffset: true,
        polygonOffsetFactor: -2,
      }),
    );
    face.position.y = 0.55;
    head.add(face);
    var stud = shadowed(new T.Mesh(new T.CylinderGeometry(0.3, 0.3, 0.2, 32), YEL));
    stud.position.y = 1.2;
    head.add(stud);

    // arms: sleeve + mitten hand, pivot at the shoulder
    function handGeo() {
      var r = 0.23,
        w = 0.16,
        yb = -Math.sqrt(r * r - w * w),
        sh = new T.Shape();
      sh.moveTo(w, yb);
      sh.absarc(0, 0, r, Math.atan2(yb, w), Math.atan2(yb, -w) + Math.PI * 2, false); // outer circle, open at the bottom
      sh.lineTo(-w, 0);
      sh.absarc(0, 0, w, Math.PI, 0, true);
      sh.lineTo(w, yb); // the U: closed at the centre, open to the outside
      var depth = 0.16,
        g = new T.ExtrudeGeometry(sh, {
          depth: depth,
          bevelEnabled: true,
          bevelThickness: 0.14,
          bevelSize: 0.06,
          bevelSegments: 8,
          curveSegments: 28,
        });
      g.translate(0, 0, -depth / 2); // hole runs front to back; the U opens downward, toward the fingertips
      var pos = g.attributes.position,
        H = depth + 0.28;
      for (var i = 0; i < pos.count; i++) {
        var k = Math.sqrt(Math.max(0.05, 1 - 0.82 * Math.pow(pos.getZ(i) / (H / 2), 2)));
        pos.setX(i, pos.getX(i) * k);
        pos.setY(i, pos.getY(i) * k);
      }
      g.computeVertexNormals();
      var nrm = g.attributes.normal,
        acc = {},
        key = function (i) {
          return pos.getX(i).toFixed(3) + ',' + pos.getY(i).toFixed(3) + ',' + pos.getZ(i).toFixed(3);
        };
      for (i = 0; i < pos.count; i++) {
        var kk = key(i),
          a = acc[kk] || (acc[kk] = [0, 0, 0]);
        a[0] += nrm.getX(i);
        a[1] += nrm.getY(i);
        a[2] += nrm.getZ(i);
      }
      for (i = 0; i < pos.count; i++) {
        var v = acc[key(i)],
          l = Math.hypot(v[0], v[1], v[2]) || 1;
        nrm.setXYZ(i, v[0] / l, v[1] / l, v[2] / l);
      }
      return g; // smooth shading so it reads as a ball
    }
    function makeArm(side) {
      var a = new T.Group();
      a.position.set(side * 1.02, 2.45, 0);
      var sl = rbox(0.42, 1.0, 0.5, 0.1, 0.05, SHIRT);
      sl.position.y = -0.5;
      a.add(sl);
      var hand = new T.Group();
      hand.position.y = -1.3;
      a.add(hand);
      hand.add(shadowed(new T.Mesh(handGeo(), YEL)));
      body.add(a);
      return a;
    }
    rig.armL = makeArm(-1);
    rig.armR = makeArm(1);

    // props
    // binoculars: parented to the head so they stay at the eyes; both hands hold the barrels
    var bino = new T.Group();
    bino.position.set(0, 0.56, 1.1);
    head.add(bino);
    var lensMat = new T.MeshPhysicalMaterial({ color: lin(0x7fc4ff), roughness: 0.05, clearcoat: 1, metalness: 0.1 });
    [-1, 1].forEach(function (sd) {
      var x = sd * 0.27;
      var barrel = shadowed(new T.Mesh(new T.CylinderGeometry(0.2, 0.2, 0.62, 28), DARK));
      barrel.rotation.x = Math.PI / 2;
      barrel.position.x = x;
      bino.add(barrel);
      var obj = shadowed(new T.Mesh(new T.CylinderGeometry(0.255, 0.23, 0.2, 28), GREY));
      obj.rotation.x = Math.PI / 2;
      obj.position.set(x, 0, 0.36);
      bino.add(obj);
      var lens = new T.Mesh(new T.CircleGeometry(0.2, 28), lensMat);
      lens.position.set(x, 0, 0.462);
      bino.add(lens);
      var eyec = shadowed(new T.Mesh(new T.CylinderGeometry(0.16, 0.18, 0.12, 24), GREY));
      eyec.rotation.x = Math.PI / 2;
      eyec.position.set(x, 0, -0.35);
      bino.add(eyec);
    });
    var bridge = rbox(0.34, 0.16, 0.34, 0.05, 0.03, GREY);
    bridge.position.set(0, 0, 0.02);
    bino.add(bridge);
    var wheel = shadowed(new T.Mesh(new T.CylinderGeometry(0.07, 0.07, 0.2, 16), RED));
    wheel.rotation.z = Math.PI / 2;
    wheel.position.set(0, 0.1, 0.02);
    bino.add(wheel);
    rig.props.binoculars = bino;
    var book = new T.Group();
    book.position.set(0, 1.85, 0.66);
    book.rotation.x = 0.2;
    book.add(rbox(1.35, 0.95, 0.12, 0.05, 0.03, RED));
    var pgs = rbox(1.24, 0.86, 0.12, 0.03, 0.02, WHITE);
    pgs.position.z = -0.11;
    book.add(pgs);
    var spine = rbox(0.13, 0.97, 0.3, 0.04, 0.02, mat(0xb8402c));
    spine.position.set(-0.64, 0, -0.06);
    book.add(spine);
    var lab = new T.Mesh(
      new T.PlaneGeometry(0.8, 0.6),
      new T.MeshStandardMaterial({
        map: decal(160, 120, function (g, w, h) {
          g.fillStyle = '#fff3d6';
          g.beginPath();
          g.moveTo(14, 4);
          g.lineTo(w - 14, 4);
          g.quadraticCurveTo(w - 4, 4, w - 4, 14);
          g.lineTo(w - 4, h - 14);
          g.quadraticCurveTo(w - 4, h - 4, w - 14, h - 4);
          g.lineTo(14, h - 4);
          g.quadraticCurveTo(4, h - 4, 4, h - 14);
          g.lineTo(4, 14);
          g.quadraticCurveTo(4, 4, 14, 4);
          g.fill();
          g.strokeStyle = '#c9a766';
          g.lineWidth = 7;
          g.lineCap = 'round';
          [
            [30, 40, 120],
            [30, 64, 100],
            [30, 88, 112],
          ].forEach(function (l) {
            g.beginPath();
            g.moveTo(l[0], l[1]);
            g.lineTo(l[2], l[1]);
            g.stroke();
          });
        }),
        transparent: true,
        roughness: 0.5,
      }),
    );
    lab.position.set(0.04, 0, 0.075);
    book.add(lab);
    body.add(book);
    rig.props.book = book;
    var lap = new T.Group();
    lap.position.set(0, 1.28, 1.12);
    var lb = rbox(1.5, 0.08, 0.95, 0.03, 0.03, GREY);
    lap.add(lb);
    var lid = rbox(1.5, 0.95, 0.08, 0.05, 0.03, GREY);
    lid.position.set(0, 0.52, 0.45);
    lid.rotation.x = -0.22;
    lap.add(lid);
    var logo = new T.Mesh(
      new T.CircleGeometry(0.1, 20),
      new T.MeshStandardMaterial({ color: lin(0x5bd96b), roughness: 0.3 }),
    );
    logo.position.set(0, 0.5, 0.5);
    logo.rotation.x = -0.22;
    lap.add(logo);
    body.add(lap);
    rig.props.laptop = lap;

    function bubble(x, y, withTail) {
      var g = new T.Group();
      g.position.set(x, y, 0.2);
      fx.add(g);
      return g;
    }
    var th = bubble(1.95, 4.5);
    var cloud = shadowed(new T.Mesh(new T.SphereGeometry(1, 28, 16), WHITE));
    cloud.scale.set(1.05, 0.62, 0.35);
    th.add(cloud);
    th.userData.dots = [-0.48, 0, 0.48].map(function (x) {
      var d = new T.Mesh(
        new T.SphereGeometry(0.15, 16, 10),
        new T.MeshStandardMaterial({ color: lin(0x2d8ffd), roughness: 0.3 }),
      );
      d.position.set(x, 0, 0.33);
      th.add(d);
      return d;
    });
    [
      [-0.95, -0.62, 0.17],
      [-1.3, -1.0, 0.1],
    ].forEach(function (s) {
      var m = shadowed(new T.Mesh(new T.SphereGeometry(s[2], 14, 10), WHITE));
      m.position.set(s[0], s[1], 0);
      th.add(m);
    });
    rig.props.thought = th;
    var ty = bubble(1.95, 4.4);
    ty.add(rbox(1.7, 0.85, 0.35, 0.4, 0.05, WHITE));
    var tail = shadowed(new T.Mesh(new T.ConeGeometry(0.2, 0.42, 3), WHITE));
    tail.position.set(-0.55, -0.62, 0);
    tail.rotation.z = 0.5;
    ty.add(tail);
    ty.userData.dots = [-0.5, 0, 0.5].map(function (x) {
      var d = new T.Mesh(
        new T.SphereGeometry(0.14, 16, 10),
        new T.MeshStandardMaterial({ color: lin(0x2d8ffd), roughness: 0.3 }),
      );
      d.position.set(x, 0, 0.2);
      ty.add(d);
      return d;
    });
    rig.props.typing = ty;
    function badge(color, mark) {
      var g = bubble(2.1, 4.25);
      var b = rbox(1.0, 0.9, 0.5, 0.12, 0.05, color);
      g.add(b);
      [-0.22, 0.22].forEach(function (x) {
        var s = shadowed(new T.Mesh(new T.CylinderGeometry(0.14, 0.14, 0.1, 18), color));
        s.position.set(x, 0.5, 0);
        g.add(s);
      });
      var dc = new T.Mesh(
        new T.PlaneGeometry(0.62, 0.62),
        new T.MeshBasicMaterial({ map: decal(128, 128, mark), transparent: true }),
      );
      dc.position.z = 0.27;
      g.add(dc);
      return g;
    }
    rig.props.check = badge(GREEN, function (g) {
      g.strokeStyle = '#fff';
      g.lineWidth = 17;
      g.lineCap = 'round';
      g.lineJoin = 'round';
      g.beginPath();
      g.moveTo(24, 68);
      g.lineTo(54, 96);
      g.lineTo(106, 32);
      g.stroke();
    });
    rig.props.question = badge(RED2, function (g) {
      g.fillStyle = '#fff';
      g.font = '700 118px "Space Grotesk", Arial, sans-serif';
      g.textAlign = 'center';
      g.textBaseline = 'middle';
      g.fillText('?', 64, 70);
    });
    var spk = new T.Group();
    fx.add(spk);
    spk.userData.stars = [
      [-2.25, 3.9, 0.3],
      [2.55, 2.4, 0.3],
      [-2.4, 1.9, 0.3],
    ].map(function (p, i) {
      var s = new T.Shape(),
        n = 4;
      for (var k = 0; k < n * 2; k++) {
        var r = k % 2 ? 0.1 : 0.34,
          a = (k * Math.PI) / n;
        (k ? s.lineTo : s.moveTo).call(s, Math.sin(a) * r, Math.cos(a) * r);
      }
      s.closePath();
      var m = new T.Mesh(
        new T.ExtrudeGeometry(s, { depth: 0.05, bevelEnabled: false }),
        new T.MeshStandardMaterial({
          color: lin(0xffd23f),
          emissive: lin(0xffb800),
          emissiveIntensity: 1.1,
          roughness: 0.3,
        }),
      );
      m.position.set(p[0], p[1], p[2]);
      spk.add(m);
      return m;
    });
    rig.props.sparkles = spk;
    var sw = new T.Mesh(
      new T.SphereGeometry(0.16, 16, 12),
      new T.MeshPhysicalMaterial({ color: lin(0x7fc4ff), roughness: 0.1, clearcoat: 1 }),
    );
    sw.scale.set(0.8, 1.2, 0.8);
    sw.position.set(0.95, 3.7, 0.5);
    fx.add(sw);
    rig.props.sweat = sw;

    rig.scene = scene;
    rig.cam = cam;
    rig.fig = fig;
    rig.body = body;
    rig.head = head;
    rig.fx = fx;
    rig.faceCanvas = faceCanvas;
    rig.faceTex = faceTex;
    return rig;
  }

  function applyPose(rig, P, st, t) {
    var R = Math.PI / 180,
      TAU = Math.PI * 2;
    rig.fig.position.set(P.bodyX, P.bodyY, 0);
    rig.fig.rotation.set(0, BASE_YAW + P.bodyYaw * R, P.bodyRoll * R);
    rig.body.scale.set(1 / Math.sqrt(P.squash), P.squash, 1 / Math.sqrt(P.squash));
    rig.head.rotation.set(P.headNod * R, P.headYaw * R, P.headRoll * R);
    rig.legL.rotation.x = -P.lLeg * R;
    rig.legR.rotation.x = -P.rLeg * R;
    rig.armL.rotation.set(-P.lFwd * R, 0, -P.lOut * R);
    rig.armR.rotation.set(-P.rFwd * R, 0, P.rOut * R);
    drawFace(rig.faceCanvas.getContext('2d'), P);
    rig.faceTex.needsUpdate = true;
    var on = PROPSET[st],
      pr = rig.props;
    for (var k in pr) pr[k].visible = on.indexOf(k) >= 0;
    var back = function (p) {
      var q = p - 1;
      return 1 + 2.70158 * q * q * q + 1.70158 * q * q;
    };
    pr.thought.position.y = 4.5 + Math.sin(t * TAU) * 0.07;
    pr.thought.userData.dots.forEach(function (d, i) {
      d.scale.setScalar(0.55 + 0.45 * (0.5 + 0.5 * Math.sin(TAU * (t * 2 - i / 3))));
    });
    pr.typing.position.y = 4.4 + Math.sin(t * TAU) * 0.04;
    pr.typing.userData.dots.forEach(function (d, i) {
      d.position.y = Math.max(0, Math.sin(TAU * (t * 2 - i * 0.12))) * 0.16;
    });
    pr.check.scale.setScalar(Math.max(0.01, back(clamp(t * 5, 0, 1))));
    pr.question.scale.setScalar(Math.max(0.01, back(clamp(t * 6, 0, 1))));
    pr.sparkles.userData.stars.forEach(function (s, i) {
      var a = 0.5 + 0.5 * Math.abs(Math.sin(Math.PI * (t * 2 + i / 3)));
      s.scale.setScalar(0.4 + 0.8 * a);
      s.rotation.z = t * TAU * (i % 2 ? -0.5 : 0.5);
    });
    pr.sweat.position.y = 3.85 - ((t * 2) % 1) * 0.45;
    pr.sweat.scale.set(0.8, 1.2, 0.8);
  }

  window.AvatarRig = {
    FPS: FPS,
    FRAME: FRAME,
    RS: RS,
    STATES: STATES,
    PROPSET: PROPSET,
    normalizeSpec: normalizeSpec,
    sampleKeys: sampleKeys,
    buildRig: buildRig,
    applyPose: applyPose,
  };
})();
