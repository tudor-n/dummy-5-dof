/* voice_panel.js - injected into index.html by server.py, after cam_panel.js. Adds the Voice tab: the
   listening mode (off / push to talk / wake word), a hold-to-talk button (V on a keyboard), the microphone
   and its level, what was heard and what it did, a guided calibration, and the settings. hearing.py does the
   listening; the server owns every state shown here, so two tablets always agree.
   Plain ES5 like index.html (Android 4.2 WebView), sharing its helpers through window.ARM. Same fixed
   1024x600 absolute layout. */
(function () {
  var A = window.ARM, $ = A.$, send = A.send, each = A.each, txt = A.txt, html = A.html, show = A.show, tog = A.tog, act = A.act;
  var VS = null, dirty = false, heard = [], hDirty = false, page = 'heard', step = 1, micOpen = false, mKey = null, CAT = null, cDirty = false;
  function esc(s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;'); }
  function q(s) { return '"' + s + '"'; }
  function wakeWord() { var w = VS && VS.settings ? VS.settings.wake_word : 'dummy'; return w.charAt(0).toUpperCase() + w.slice(1); }

  var css = document.createElement('style');
  css.textContent = [
    '.vchip{height:26px;line-height:24px;padding:0 10px;border:1px solid #3a3a3a;border-radius:3px;color:#8a8a8a;font-weight:600;font-size:11px;letter-spacing:.1em;white-space:nowrap}',
    '.vchip.g{border-color:#30d158;color:#30d158}.vchip.a{border-color:#ffb020;color:#ffb020}.vchip.w{border-color:#fff;color:#fff}.vchip.r{border-color:#d92d20;color:#ff6a5c}',
    '.b.vsp{height:36px;line-height:34px;font-size:11px;letter-spacing:.04em}',
    '.b.vptt{height:104px;line-height:102px;font-size:15px}.b.vptt.on{background:#30d158;border-color:#30d158;color:#000}',
    '.vmt{background:#262626;border-radius:2px;overflow:hidden}.vmf{position:absolute;left:0;top:0;height:100%;width:0;background:#8a8a8a}.vmf.sp{background:#30d158}',
    '.vmn{position:absolute;top:0;width:2px;height:100%;background:#000;display:none}',
    '.vrow{height:44px;cursor:pointer}.vrow .vrl{position:absolute;left:0;top:0;line-height:44px;font-size:14px;font-weight:500;white-space:nowrap}',
    '.vrow .vrh{position:absolute;left:78px;top:0;line-height:44px;font-size:12px;color:#5c5c5c;white-space:nowrap}.vrow.prs .vrl{color:#8a8a8a}',
    // the dot in the tab label shows the listening state from every tab
    '.vdot{display:none;width:7px;height:7px;border-radius:4px;margin-right:8px;vertical-align:middle;position:relative;top:-2px;background:#5c5c5c}',
    '.vdot.on{display:inline-block}.vdot.g{background:#30d158}.vdot.a{background:#ffb020}.vdot.w{background:#fff}.vdot.r{background:#d92d20}',
    '.vh{position:relative;height:58px;border-bottom:1px solid #1a1a1a}',
    '.vh .vt{position:absolute;left:0;top:11px;width:64px;font-size:11px;line-height:14px;color:#5c5c5c}',
    '.vh .v1{position:absolute;left:70px;top:8px;width:446px;font-size:16px;line-height:20px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.vh .v1.f{color:#5c5c5c}',
    '.vh .v2{position:absolute;left:70px;top:32px;width:446px;font-size:12px;line-height:16px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#8a8a8a}',
    '.vh .v2.g{color:#30d158}.vh .v2.a{color:#ffb020}.vh .v2.r{color:#ff6a5c}.vh .v2.w{color:#fff}',
    '.vh .vms{position:absolute;right:54px;top:11px;font-size:11px;line-height:14px;color:#5c5c5c;text-align:right;white-space:nowrap}',
    '.vh .vpp{position:absolute;right:0;top:7px;width:44px;height:44px;line-height:42px;text-align:center;border:1px solid #3a3a3a;border-radius:3px;font-size:13px;cursor:pointer}.vh .vpp.prs{background:#fff;color:#000}',
    '.vst{position:absolute;left:0;width:200px;height:56px;border-bottom:1px solid #1a1a1a;cursor:pointer}',
    '.vst .dt{position:absolute;left:12px;top:24px;width:8px;height:8px;border-radius:4px;border:1px solid #5c5c5c}.vst.done .dt{background:#30d158;border-color:#30d158}',
    '.vst .nm{position:absolute;left:30px;top:10px;font-weight:500;font-size:14px;line-height:18px;color:#8a8a8a;white-space:nowrap}',
    '.vst .sb{position:absolute;left:30px;top:30px;font-size:11px;line-height:14px;color:#5c5c5c;white-space:nowrap;overflow:hidden;width:166px;text-overflow:ellipsis}',
    '.vst.cur{background:#fff}.vst.cur .nm{color:#000;font-weight:600}.vst.cur .sb{color:#3a3a3a}.vst.prs{background:#1a1a1a}.vst.cur.prs{background:#d0d0d0}',
    '.vct{font-weight:600;font-size:24px;line-height:28px}.vci{margin-top:8px;font-size:14px;line-height:20px;color:#8a8a8a}',
    '.vcv{font-size:14px;line-height:20px}.vcv.g{color:#30d158}.vcv.a{color:#ffb020}.vcv.r{color:#ff6a5c}',
    '.vcp{font-weight:600;font-size:30px;line-height:36px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.vcp.f{color:#5c5c5c;font-weight:400;font-size:18px}',
    '.vlr{display:inline-block;vertical-align:top;height:36px;line-height:34px;padding:0 6px 0 12px;margin:0 8px 8px 0;border:1px solid #3a3a3a;border-radius:18px;font-size:14px;cursor:pointer;white-space:nowrap}',
    '.vlr span{display:inline-block;width:24px;text-align:center;color:#8a8a8a}.vlr.prs{background:#fff;color:#000}',
    '.vmr{position:absolute;left:0;width:600px;height:52px;line-height:52px;padding:0 16px;border-bottom:1px solid #1a1a1a;font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:pointer}',
    '.vmr.on{background:#fff;color:#000;font-weight:600}.vmr.prs{background:#1a1a1a}',
    // the Commands page: a group label, then one row per command
    '.vcg{font-size:11px;line-height:12px;letter-spacing:.1em;color:#5c5c5c;font-weight:600;text-transform:uppercase;margin:16px 0 4px}',
    '.vcr{font-size:14px;line-height:20px;padding:5px 0;border-bottom:1px solid #1a1a1a}.vcr .d{color:#8a8a8a}',
    '.vca{font-size:12px;line-height:16px;color:#5c5c5c}'
  ].join('\n');
  document.head.appendChild(css);
  function el(h) { var d = document.createElement('div'); d.innerHTML = h; return d.firstChild; }
  function B(cls, a, l, t, w, label, extra) {
    return '<div class="x b ' + cls + '" data-a="' + a + '" style="left:' + l + 'px;top:' + t + 'px' + (w ? ';width:' + w + 'px;padding:0' : '') + '"' + (extra || '') + '>' + label + '</div>';
  }
  function meter(id, l, t, w, h) {
    return '<div class="x vmt" style="left:' + l + 'px;top:' + t + 'px;width:' + w + 'px;height:' + h + 'px"><div id="' + id + 'f" class="vmf"></div><div id="' + id + 'n" class="vmn"></div></div>';
  }
  function sw(id, a, t, label, hint) {
    return '<div id="' + id + '" class="x vrow" data-a="' + a + '" style="left:16px;top:' + t + 'px;width:328px"><span class="vrl">' + label + '</span><span class="vrh">' + hint +
      '</span><span class="sw s2" style="right:0;top:9px"><i></i></span></div>';
  }

  // ---------------- the tab (body coordinates: y 0 = just under the top bar) ----------------
  var tab = document.querySelector('.tab[data-t=voice]');
  if (tab) tab.innerHTML = '<span id="vdot" class="vdot"></span>Voice';
  var view = el('<div id="voice" class="v" style="display:none"></div>');
  var STEPS = [[1, 'Mic check'], [2, 'Quiet room'], [3, 'Your voice']];
  var h = [
    // left: how it listens
    '<div class="x br" style="left:0;top:0;width:360px;height:472px">',
    ' <div class="x lb" style="left:16px;top:17px">Listening</div>',
    ' <div id="vstate" class="x vchip" style="right:16px;top:10px">OFF</div>',
    ' <div class="x pl" data-a="vmode" data-m="off" style="left:16px;top:44px;width:92px">Off</div>',
    ' <div class="x pl" data-a="vmode" data-m="ptt" style="left:114px;top:44px;width:112px">Push to talk</div>',
    ' <div class="x pl" data-a="vmode" data-m="wake" style="left:232px;top:44px;width:112px">Wake word</div>',
    ' ' + B('vptt', 'vptt', 16, 100, 328, 'Hold to talk', ' id="vptt"'),
    ' <div id="vpttn" class="x f" style="left:16px;top:210px;width:328px;font-size:12px;line-height:14px"></div>',
    ' <div class="x lb" style="left:16px;top:240px">Microphone</div>',
    ' <div id="vmic" class="x fld" data-a="vmic" style="left:16px;top:256px;width:328px;font-size:14px"></div>',
    ' ' + meter('vlm', 16, 314, 328, 10),
    ' <div id="vlmt" class="x m f" style="left:16px;top:330px;width:328px;font-size:11px;line-height:13px;white-space:nowrap"></div>',
    ' ' + sw('vdry', 'vdry', 352, 'Dry run', 'hear and show; only stop acts'),
    ' ' + sw('vsnd', 'vsnd', 398, 'Sounds', 'beep when it hears the name or acts'),
    ' <div id="vdev" class="x m f" style="left:16px;top:450px;width:328px;font-size:11px;line-height:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis"></div>',
    '</div>',
    // right: what it heard / calibration / settings
    '<div class="x" style="left:360px;top:0;width:664px;height:472px">',
    ' <div class="x pl" data-a="vpage" data-p="heard" style="left:16px;top:10px;width:88px">Heard</div>',
    ' <div class="x pl" data-a="vpage" data-p="cmds" style="left:110px;top:10px;width:102px">Commands</div>',
    ' <div class="x pl" data-a="vpage" data-p="cal" style="left:218px;top:10px;width:96px">Calibrate</div>',
    ' <div class="x pl" data-a="vpage" data-p="set" style="left:320px;top:10px;width:90px">Settings</div>',
    ' <div class="x pl" data-a="vpage" data-p="per" style="left:416px;top:10px;width:106px">Personality</div>',
    ' <div class="x pl" data-a="vpage" data-p="appy" style="left:528px;top:10px;width:60px">Appy</div>',
    ' <div id="vclr" class="x tl" data-a="vclr" style="right:16px;top:10px;height:44px;line-height:44px;padding:0 4px">Clear</div>',
    // heard
    ' <div id="vpgheard" class="x" style="left:0;top:64px;width:664px;height:408px">',
    '  <div id="vsay" class="x" style="left:16px;top:6px;width:632px;font-size:14px;line-height:18px;color:#8a8a8a"></div>',
    '  <div id="vlist" class="x scroll" style="left:16px;top:34px;width:632px;height:366px"></div>',
    ' </div>',
    // commands: everything he understands, from hearing.py's own tables (voice_catalog)
    ' <div id="vpgcmds" class="x" style="left:0;top:64px;width:664px;height:408px;display:none">',
    '  <div id="vcmdh" class="x" style="left:16px;top:6px;width:632px;font-size:14px;line-height:18px;color:#8a8a8a"></div>',
    '  <div id="vcmds" class="x scroll" style="left:16px;top:28px;width:632px;height:372px"></div>',
    ' </div>',
    // calibrate: three steps on the left, the current one on the right
    ' <div id="vpgcal" class="x" style="left:0;top:64px;width:664px;height:408px;display:none">',
    '  <div class="x" style="left:16px;top:0;width:200px;height:168px">'
  ];
  each(STEPS, function (s, i) { h.push('<div id="vcs' + s[0] + '" class="vst" data-a="vstep" data-s="' + s[0] + '" style="top:' + (i * 56) + 'px"><span class="dt"></span><span class="nm">' + s[0] + '  ' + s[1] + '</span><span id="vcsb' + s[0] + '" class="sb"></span></div>'); });
  h.push('  </div>',
    '  <div id="vcc1" class="x" style="left:232px;top:0;width:416px;height:400px">',
    '   <div class="vct">Mic check</div>',
    '   <div class="vci">Turn on Push to talk or Wake word, then talk from where you usually stand. The bar should jump well past the dark noise mark. If it barely moves, pick another microphone or bring it closer.</div>',
    '   ' + meter('vcm', 0, 150, 416, 18),
    '   <div id="vcmt" class="x m f" style="left:0;top:176px;width:416px;font-size:12px;line-height:14px;white-space:nowrap"></div>',
    '   <div id="vcmv" class="x vcv" style="left:0;top:202px;width:416px"></div>',
    '   ' + B('', 'vmic', 0, 340, 200, 'Choose microphone') + B('pr', 'vstep', 296, 340, 120, 'Next', ' data-s="2"'),
    '  </div>',
    '  <div id="vcc2" class="x" style="left:232px;top:0;width:416px;height:400px;display:none">',
    '   <div class="vct">Quiet room</div>',
    '   <div class="vci">Press Start and stay quiet for 8 seconds. Let the arm move meanwhile if you can (jog it, or press Start pose): servo noise must not count as speech. It sets how sure it must be that someone is talking.</div>',
    '   <div id="vcqv" class="x vcv" style="left:0;top:170px;width:416px"></div>',
    '   ' + B('', 'vquiet', 0, 340, 200, 'Start · 8 s', ' id="vcqb"') + B('pr', 'vstep', 296, 340, 120, 'Next', ' data-s="3"'),
    '  </div>',
    '  <div id="vcc3" class="x" style="left:232px;top:0;width:416px;height:400px;display:none">',
    '   <div class="vct">Your voice</div>',
    '   <div class="vci">Say each phrase when it shows, the way you normally would, from where you normally stand. Two takes each. Where it hears you a little differently, it learns that.</div>',
    '   <div id="vcp" class="x vcp" style="left:0;top:130px;width:416px"></div>',
    '   <div id="vcpn" class="x m f" style="left:0;top:174px;width:416px;font-size:12px;line-height:14px"></div>',
    '   <div id="vcpl" class="x vcv" style="left:0;top:200px;width:416px;height:120px;overflow:hidden"></div>',
    '   <div id="vctb" class="x b" data-a="vtrain" style="left:0;top:340px;width:200px;padding:0">Start</div>',
    '   ' + B('pr', 'vmode', 216, 340, 200, 'Use wake word', ' id="vcuse" data-m="wake"'),
    '  </div>',
    ' </div>',
    // settings
    ' <div id="vpgset" class="x" style="left:0;top:64px;width:664px;height:408px;display:none">');
  // [key, label, hint, min, max, step, decimals, unit]
  var SLD = [['vad_threshold', 'Speech threshold', 'lower hears quieter speech, higher ignores more noise', 0.3, 0.9, 0.05, 2, ''],
    ['end_silence', 'Pause before acting', 'the quiet that ends what you said', 0.3, 1.2, 0.05, 2, ' s'],
    ['awake_window', 'Listen after the name', 'after just the name, how long it waits', 2, 10, 1, 0, ' s']];
  // the Personality page's two, the same way: the slider works in its own units, the server gets value / s[8]
  var PSLD = [['gesture_size', 'Size', 'how big the gestures are', 50, 150, 10, 0, '%', 100],
    ['gesture_speed', 'Gesture speed', 'whatever the speed slider says', 60, 180, 10, 0, ' \u00b0/s', 1]];
  function sv(s, v) { return (+v).toFixed(s[6]) + s[7]; }
  function sliderHTML(s, t) {
    return '<div class="x sl2" style="left:16px;top:' + t + 'px;width:200px;font-size:14px;line-height:18px;color:#fff">' + s[1] + '<br><span class="f" style="font-size:11px;line-height:14px">' + s[2] + '</span></div>' +
      A.hSliderHTML('vs_' + s[0], 228, t - 6, 330) + '<div id="vsv_' + s[0] + '" class="x m" style="left:568px;top:' + (t + 10) + 'px;width:80px;font-size:16px;line-height:20px;text-align:right"></div>';
  }
  function perSliders() { var o = ''; each(PSLD, function (s, i) { o += sliderHTML(s, 128 + i * 40); }); return o; }
  // life (life.py): mode, how often he moves on his own, quiet hours, his mood and why he is still
  var LMODES = [['off', 'Off'], ['dozing', 'Dozing'], ['awake', 'Awake']];
  var PLACE = { desk: 'at the desk', workbench: 'at the bench', doorway: 'in the doorway', corner: 'in the corner', out: 'out' };
  var BARS = [['lbh', 'Happy'], ['lbe', 'Energy'], ['lba', 'Needs attention']];
  var WHAT = { praise: 'praised', scold: 'scolded', thanks: 'thanked', hello: 'greeted', appy_tease: 'teased by Appy', appy_praise: 'praised by Appy' };
  function stepHTML(id, l, t) {
    var st = 'height:32px;line-height:30px;padding:0;width:32px;font-size:16px;letter-spacing:0';
    return '<div class="x b" data-a="vqh" data-k="' + id + '" data-d="-1" style="left:' + l + 'px;top:' + t + 'px;' + st + '">' + A.MINUS + '</div>' +
      '<div id="' + id + 'v" class="x m" style="left:' + (l + 34) + 'px;top:' + t + 'px;width:30px;font-size:15px;line-height:32px;text-align:center"></div>' +
      '<div class="x b" data-a="vqh" data-k="' + id + '" data-d="1" style="left:' + (l + 66) + 'px;top:' + t + 'px;' + st + '">+</div>';
  }
  function lifeHTML() {
    var o = '';
    each(LMODES, function (m, i) { o += '<div class="x pl" data-a="vlife" data-m="' + m[0] + '" style="left:' + (16 + i * 102) + 'px;top:208px;width:96px">' + m[1] + '</div>'; });
    o += '<div class="x" style="left:16px;top:258px;width:150px;font-size:14px;line-height:18px;color:#fff">Idle moves</div>' +
      '<div id="vlidl" class="x m" style="left:150px;top:258px;width:158px;font-size:13px;line-height:18px;text-align:right"></div>' +
      A.hSliderHTML('vs_idle_every', 16, 266, 292) +
      '<div class="x" style="left:16px;top:312px;width:48px;font-size:14px;line-height:32px;color:#fff">Quiet</div>' +
      stepHTML('vqf', 64, 312) + '<div class="x f" style="left:168px;top:312px;width:28px;font-size:13px;line-height:32px;text-align:center">to</div>' + stepHTML('vqt', 200, 312);
    each(BARS, function (b, i) {
      var t = 214 + i * 22;
      o += '<div class="x lb" style="left:340px;top:' + (t + 2) + 'px">' + b[1] + '</div>' +
        '<div class="x" style="left:476px;top:' + (t + 2) + 'px;width:172px;height:10px;border:1px solid #3a3a3a"><div id="' + b[0] + '" class="x" style="left:0;top:0;width:0;height:10px;background:#fff"></div>' +
        (i == 0 ? '<div class="x" style="left:85px;top:-3px;width:1px;height:16px;background:#5c5c5c"></div>' : '') + '</div>';
    });
    o += '<div id="vlwhy" class="x" style="left:340px;top:284px;width:308px;height:18px;font-size:13px;line-height:18px;white-space:nowrap;overflow:hidden"></div>' +
      '<div id="vlev" class="x vcv f" style="left:340px;top:326px;width:308px;height:48px;font-size:13px;line-height:16px;overflow:hidden;white-space:pre"></div>';
    o += '<div id="vlplace" class="x" style="left:340px;top:304px;width:308px;height:18px;font-size:13px;line-height:18px;white-space:nowrap;overflow:hidden"></div>';
    // a tap saves where the arm is now as that pose or spot (it never goes there): "Save:" says so. 16..332, clear of #vlev (340)
    o += '<div class="x f" style="left:16px;top:348px;width:42px;font-size:13px;line-height:36px">Save:</div>';
    o += B('vsp', 'vperch', 62, 348, 50, 'Perch', ' id="vperch"');
    each(SPOTS, function (n, i) { o += B('vsp', 'vspot', 117 + i * 55, 348, 50, n[1], ' id="vsp_' + n[0] + '" data-n="' + n[0] + '"'); });
    return '  ' + o;
  }
  var FOOT = 'Needs Live on. STOP ends gestures. Save each spot from the perch, markers in view; hold one to clear it.';
  var SPOTS = [['desk', 'Desk'], ['appy', 'Appy'], ['bench', 'Bench'], ['door', 'Door']];
  var TRY = [['nod', 'Nod'], ['shake', 'Shake'], ['dance', 'Dance'], ['wave', 'Wave'], ['bow', 'Bow'], ['huh', 'Huh?'], ['sad', 'Sad']];
  function tryButtons() { var o = ''; each(TRY, function (g, i) { o += B('', 'vgest', 60 + i * 84, 52, 78, g[1], ' data-g="' + g[0] + '"'); }); return o; }
  each(SLD, function (s, i) { h.push(sliderHTML(s, 4 + i * 74)); });
  h.push('  <div class="x sl2" style="left:16px;top:232px;width:200px;font-size:14px;line-height:18px;color:#fff">Speech model<br><span class="f" style="font-size:11px;line-height:14px">small is quick and plenty for commands</span></div>',
    '  <div class="x pl" data-a="vmodel" data-v="small.en" style="left:228px;top:228px;width:104px">Small</div>',
    '  <div class="x pl" data-a="vmodel" data-v="medium.en" style="left:338px;top:228px;width:104px">Medium</div>',
    '  <div class="x pl" data-a="vmodel" data-v="large-v3-turbo" style="left:448px;top:228px;width:104px">Turbo</div>',
    '  <div id="vconf" class="x vrow" data-a="vconf" style="left:16px;top:282px;width:632px"><span class="vrl">Confirm picks</span><span class="vrh" style="left:212px">a spoken pick hovers over what it found and waits for yes</span><span class="sw s2" style="right:0;top:9px"><i></i></span></div>',
    '  <div class="x lb" style="left:16px;top:346px">Learned from your voice</div>',
    '  <div id="vforall" class="x tl" data-a="vforall" style="right:16px;top:332px;height:40px;line-height:40px">Forget all</div>',
    '  <div id="vlearn" class="x" style="left:16px;top:364px;width:632px;height:44px;overflow:hidden"></div>',
    ' </div>',
    // personality: nod, shake, dance (gestures.py; the server runs them)
    ' <div id="vpgper" class="x" style="left:0;top:64px;width:664px;height:408px;display:none">',
    '  <div id="vper" class="x vrow" data-a="vper" style="left:16px;top:2px;width:150px"><span class="vrl">Personality</span><span class="sw s2" style="right:0;top:9px"><i></i></span></div>',
    '  <div id="vclap" class="x vrow" data-a="vclap" style="left:178px;top:2px;width:150px"><span class="vrl">Gripper clap</span><span class="sw s2" style="right:0;top:9px"><i></i></span></div>',
    // testing: his own moves every 20-40 s, to watch him and Appy without long waits (only the timing changes)
    '  <div id="vchat" class="x vrow" data-a="vchat" style="left:340px;top:2px;width:144px"><span class="vrl">Chatty test</span><span class="sw s2" style="right:0;top:9px"><i></i></span></div>',
    // debugging life and Appy: no hush, no gaps, no quiet hours (memory only: off at every restart). The hand check is a
    // second step, shown only under it, and takes two taps to switch off; the footnote turns into a red banner meanwhile
    '  <div id="vdbg" class="x vrow" data-a="vdbg" style="left:496px;top:2px;width:152px"><span class="vrl">No limits</span><span class="sw s2" style="right:0;top:9px"><i></i></span></div>',
    '  <div id="vdbgh" class="x tl" data-a="vdbgh" style="right:16px;top:100px;height:24px;line-height:24px;display:none"></div>',
    '  <div class="x lb" style="left:16px;top:66px">Try</div>',
    '  ' + tryButtons(),
    '  <div id="vglast" class="x vcv" style="left:60px;top:102px;width:588px;height:22px;font-size:13px;line-height:22px;overflow:hidden;white-space:nowrap"></div>',
    perSliders(),
    lifeHTML(),
    '  <div id="vfoot" class="x f" style="left:16px;top:388px;width:632px;font-size:11px;line-height:14px;white-space:nowrap;overflow:hidden">' + FOOT + '</div>',
    ' </div>',
    // Appy: his grudge, and each of Appy's lines with what he did and why (life.py appy_log)
    ' <div id="vpgappy" class="x" style="left:0;top:64px;width:664px;height:408px;display:none">',
    '  <div class="x lb" style="left:16px;top:10px">Grudge at Appy</div>',
    '  <div id="vagv" class="x m" style="right:16px;top:2px;width:80px;font-size:18px;line-height:24px;text-align:right"></div>',
    '  <div class="x" style="left:16px;top:30px;width:630px;height:14px;border:1px solid #3a3a3a">',
    '   <div id="vagb" class="x" style="left:0;top:0;width:0;height:14px;background:#ff6a5c"></div>',
    '   <div class="x" style="left:189px;top:-3px;width:1px;height:20px;background:#8a8a8a"></div>',
    '   <div class="x" style="left:378px;top:-3px;width:1px;height:20px;background:#8a8a8a"></div>',
    '  </div>',
    '  <div class="x f" style="left:16px;top:50px;font-size:11px;line-height:14px">0</div>',
    '  <div class="x f" style="left:192px;top:50px;font-size:11px;line-height:14px">0.3 grudging</div>',
    '  <div class="x f" style="left:381px;top:50px;font-size:11px;line-height:14px">0.6 refuses</div>',
    '  <div class="x f" style="right:16px;top:50px;font-size:11px;line-height:14px">1</div>',
    '  <div class="x f" style="left:16px;top:68px;width:632px;font-size:11px;line-height:14px">A dig from Appy adds 0.2, praise takes 0.15 off, and it halves every 2 hours. The higher it is, the more he mocks and turns his back, and the longer he keeps an exchange going. Appy\'s orders: from 0.3 he does them, then shakes his head; from 0.6 he refuses.</div>',
    '  <div id="vagst" class="x vcv" style="left:16px;top:114px;width:632px;height:20px;font-size:13px;line-height:20px;white-space:nowrap;overflow:hidden"></div>',
    '  <div class="x lb" style="left:16px;top:146px">What he did, and why</div>',
    '  <div id="vaglog" class="x scroll" style="left:16px;top:164px;width:632px;height:238px"></div>',
    ' </div>',
    '</div>',
    // microphone picker, over the whole tab
    '<div id="vmicp" class="x" style="left:0;top:0;width:1024px;height:472px;background:#000;display:none">',
    ' <div class="x lb" style="left:16px;top:20px">Microphone</div>',
    ' <div class="x f" style="left:140px;top:16px;font-size:13px;line-height:18px">the system default follows whatever input is selected in the sound settings</div>',
    ' ' + B('pr h44', 'vmicx', 892, 8, 116, 'Close'),
    ' <div id="vmicl" class="x scroll" style="left:16px;top:64px;width:600px;height:400px"></div>',
    '</div>');
  view.innerHTML = h.join('');
  $('app').insertBefore(view, $('abar'));
  A.addView('voice', view);

  // ---------------- controls ----------------
  function set(k, v) { send({ type: 'voice_set', key: k, value: v }); }
  act('vmode', { tap: function (e) { set('mode', e.getAttribute('data-m')); } });
  act('vdry', { tap: function () { set('dry_run', !(VS && VS.settings.dry_run)); } });
  act('vsnd', { tap: function () { set('sounds', !(VS && VS.settings.sounds)); } });
  act('vmodel', { tap: function (e) { set('model', e.getAttribute('data-v')); } });
  act('vpage', { tap: function (e) { page = e.getAttribute('data-p'); dirty = hDirty = true; A.schedule(); } });
  act('vstep', { tap: function (e) { step = +e.getAttribute('data-s'); dirty = true; A.schedule(); } });
  act('vclr', { tap: function () { heard = []; hDirty = true; A.schedule(); } });
  act('vquiet', { tap: function () { send({ type: 'voice_train', op: 'quiet' }); } });
  act('vtrain', { tap: function () { send({ type: 'voice_train', op: VS && VS.train && VS.train.on ? 'cancel' : 'start' }); } });
  act('vforget', { tap: function (e) { set('forget', [e.getAttribute('data-k'), e.getAttribute('data-v')]); } });
  act('vforall', { tap: function (e) { A.twice(e, function () { set('forget_all', true); }); } });
  act('vplay', { tap: function (e) { try { new Audio('/voice_clip?id=' + e.getAttribute('data-id')).play(); } catch (x) { } } });
  function micPick(on) { micOpen = on; show($('vmicp'), on); if (on) send({ type: 'voice_mics' }); mKey = null; dirty = true; A.schedule(); }
  act('vmic', { tap: function () { micPick(true); } });
  act('vmicx', { tap: function () { micPick(false); } });
  act('vmicsel', { tap: function (e) { set('mic', e.getAttribute('data-id')); micPick(false); } });
  // the server's values move the sliders too (Slider.set ignores them while a finger drags)
  var SL = {};
  each(SLD.concat(PSLD), function (s) {
    SL[s[0]] = A.Slider($('vs_' + s[0]), { size: 330, thumb: 32, min: s[3], max: s[4], step: s[5],
      onInput: function (v) { txt($('vsv_' + s[0]), sv(s, v)); }, onEnd: function (v) { set(s[0], v / (s[8] || 1)); } });
  });
  SL.idle_every = A.Slider($('vs_idle_every'), { size: 292, thumb: 32, min: 30, max: 600, step: 10,
    onInput: function (v) { txt($('vlidl'), 'about every ' + Math.round(v) + ' s'); }, onEnd: function (v) { set('idle_every', v); } });
  act('vper', { tap: function () { set('personality', !(VS && VS.settings.personality)); } });
  act('vclap', { tap: function () { set('dance_clap', !(VS && VS.settings.dance_clap)); } });
  act('vchat', { tap: function () { set('chatty', !(VS && VS.settings.chatty)); } });
  function dbg() { return (VS && VS.debug) || { timing: false, hand_check: true }; }
  act('vdbg', { tap: function () { send({ type: 'debug', timing: !dbg().timing }); } });
  act('vdbgh', { tap: function (e) {      // off takes a second tap (A.twice); back on is one
    if (!dbg().hand_check) send({ type: 'debug', hand_check: true });
    else A.twice(e, function () { send({ type: 'debug', hand_check: false }); });
  } });
  act('vconf', { tap: function () { set('pick_confirm', !(VS && VS.settings.pick_confirm)); } });
  act('vlife', { tap: function (e) { set('life_mode', e.getAttribute('data-m')); } });
  act('vqh', { tap: function (e) {
    var k = e.getAttribute('data-k') == 'vqf' ? 'quiet_from' : 'quiet_to', v = VS && VS.settings[k];
    if (v != null) set(k, (v + 24 + (+e.getAttribute('data-d'))) % 24);
  } });
  act('vperch', { tap: function () { send({ type: 'setperch' }); } });
  // a spot: tap saves where he faces now, hold 0.7 s clears it (the release after a hold does nothing more)
  act('vspot', {
    down: function (e) { e._lp = false; clearTimeout(e._lt); e._lt = setTimeout(function () { e._lp = true; send({ type: 'clearspot', name: e.getAttribute('data-n') }); }, 700); },
    up: function (e) { clearTimeout(e._lt); },
    tap: function (e) { if (e._lp) e._lp = false; else send({ type: 'setspot', name: e.getAttribute('data-n') }); }
  });
  act('vgest', { tap: function (e) { send({ type: 'gesture', name: e.getAttribute('data-g') }); } });
  // push to talk: resent every 100 ms while held, like creep, so a lost release ends it after the server's 0.4 s
  var pttRep = null;
  function pttDown() { if (pttRep) return; send({ type: 'voice_ptt', on: true }); pttRep = setInterval(function () { send({ type: 'voice_ptt', on: true }); }, 100); }
  function pttUp() { if (!pttRep) return; clearInterval(pttRep); pttRep = null; send({ type: 'voice_ptt', on: false }); }
  act('vptt', { down: pttDown, up: pttUp });
  // V on a keyboard is push to talk from any tab, unless something is being typed
  function typing(e) {
    var tn = e.target && e.target.tagName, kb = $('kb');
    return A.pad.id || (kb && kb.style.display != 'none') || tn == 'INPUT' || tn == 'TEXTAREA' || tn == 'SELECT';
  }
  document.addEventListener('keydown', function (e) {
    if (e.keyCode != 86 || e.ctrlKey || e.altKey || e.metaKey || e.repeat || typing(e)) return;
    if (!VS || VS.mode == 'off') return;
    pttDown(); e.preventDefault();
  });
  document.addEventListener('keyup', function (e) { if (e.keyCode == 86) pttUp(); });
  window.addEventListener('blur', pttUp);

  // ---------------- rendering ----------------
  var ST = { off: ['OFF', ''], loading: ['LOADING', 'a'], error: ['ERROR', 'r'], listening: ['LISTENING', 'g'], ready: ['READY', 'w'],
    hearing: ['HEARING', 'w'], thinking: ['THINKING', 'w'], awake: ['SAY IT', 'a'], training: ['CALIBRATING', 'a'], quiet: ['QUIET CHECK', 'a'] };
  function stateOf() { return !VS ? 'off' : !VS.ok ? 'error' : VS.state; }
  function renderDot() {
    var s = stateOf(), d = $('vdot');
    if (!d) return;
    var c = s == 'off' ? '' : s == 'error' ? 'r' : s == 'listening' ? 'g' : s == 'ready' ? '' : s == 'hearing' || s == 'thinking' ? 'w' : 'a';
    A.cls(d, 'vdot' + (s == 'off' ? '' : ' on') + (c ? ' ' + c : ''));
  }
  function db(v) { return v == null ? A.MINUS : A.f0(v) + ' dB'; }
  function levels() { return 'now ' + db(VS.level) + ' · room ' + db(VS.noise_db) + ' · last speech ' + db(VS.speech_db); }
  function fill(id, level, noise, speech) {
    var w = Math.max(0, Math.min(1, (level + 60) / 60)), f = $(id + 'f'), n = $(id + 'n');
    var pc = Math.round(w * 1000) / 10 + '%'; if (f._w !== pc) { f._w = pc; f.style.width = pc; }
    tog(f, 'sp', !!speech);
    show(n, noise != null);
    if (noise != null) { var np = Math.round(Math.max(0, Math.min(1, (noise + 60) / 60)) * 1000) / 10 + '%'; if (n._l !== np) { n._l = np; n.style.left = np; } }
  }
  function renderLeft() {
    var s = stateOf(), st = ST[s] || [s.toUpperCase(), ''], on = VS && VS.mode != 'off' && VS.ok, cf = VS ? VS.settings : null;
    if (VS && VS.ask) st = ['SAY YES \u00b7 ' + Math.ceil(VS.ask.left) + ' s', 'a'];
    txt($('vstate'), !VS ? 'OFF' : !VS.ok ? 'NOT INSTALLED' : st[0] + (cf && cf.dry_run && s != 'off' ? ' · DRY RUN' : ''));
    A.cls($('vstate'), 'x vchip' + (st[1] ? ' ' + st[1] : ''));
    each(view.querySelectorAll('[data-a=vmode]'), function (e) { if (e.id != 'vcuse') tog(e, 'on', !!VS && VS.mode == e.getAttribute('data-m')); });
    tog($('vptt'), 'dis', !on || s == 'loading' || s == 'error'); tog($('vptt'), 'on', !!VS && VS.ptt);
    txt($('vpttn'), VS && VS.mode == 'wake' ? 'or hold V on a keyboard. Holding it skips the name.' : 'or hold V on a keyboard, from any tab');
    var mic = VS ? VS.mics.filter(function (m) { return m.id == VS.settings.mic; })[0] : null;
    txt($('vmic'), mic ? mic.name : VS && VS.settings.mic ? VS.settings.mic + ' (not found)' : 'System default');
    var live = VS && VS.ok && s != 'off' && s != 'error';
    fill('vlm', live ? VS.level : -90, live ? VS.noise_db : null, live && VS.speech);
    txt($('vlmt'), live ? levels() : '');
    tog($('vdry'), 'on', !!cf && cf.dry_run); tog($('vsnd'), 'on', !!cf && cf.sounds);
    var bad = !VS || !VS.ok || s == 'error';
    var dev = !VS ? '' : bad ? VS.why : VS.note ? VS.note
      : VS.device ? cf.model + ' on the ' + (VS.device == 'cuda' ? 'GPU' : 'CPU') + (VS.asr_ms != null ? ' · ' + VS.asr_ms + ' ms per phrase' : '') : '';
    txt($('vdev'), dev); A.cls($('vdev'), 'x m' + (bad ? ' vcv r' : ' f'));
  }
  // one line per event: what was said, then what it meant / did
  function line(ev) {
    var k = ev.kind, src = ev.source == 'ptt' ? 'push to talk · ' : '', ww = q(wakeWord());
    if (k == 'command') return [ev.ok ? 'g' : 'a', src + said(ev).toUpperCase() + ' ' + A.RARR + ' ' + ev.result];
    if (k == 'wake') return ['a', ww + ' ' + A.RARR + ' listening for the command' + (ev.result ? ' · ' + ev.result : '')];
    if (k == 'nowake') return ['', 'no ' + ww + ' first: ignored'];
    if (k == 'unknown') return [ev.wake || ev.source == 'ptt' ? 'a' : '', src + 'not a command' + (ev.hint ? ': ' + ev.hint : '') + (ev.result ? ' \u00b7 ' + ev.result : '')];
    if (k == 'noise') return ['', 'noise, not speech: ignored'];
    if (k == 'empty') return ['', src + 'heard nothing'];
    if (k == 'train') { var r = ev.train; return [r.ok ? 'g' : 'a', 'calibration: ' + (r.ok ? 'understood' : r.why) + learnedText(r.learned)]; }
    return ['', k];
  }
  // what a command was, as said: ev.say names a pick's object, and the amount of a step goes after it
  function said(ev) {
    var a = ev.arg || {}, c = ev.cmd;
    var s = c == 'yes' ? 'answer: yes' : c == 'no' ? 'answer: no' : ev.say;
    return s + (a.n != null ? ' ' + a.n + (a.unit ? ' ' + a.unit : '') : a.size == 'small' ? ' a bit' : a.size == 'big' ? ' a lot' : '');
  }
  function meaning(k) { return k == 'wake' ? wakeWord() : k == 'follow' ? 'come here' : k == 'home' ? 'start pose' : k; }
  function learnedList(l) { return l.map(function (x) { return q(x[1]) + ' = ' + meaning(x[0]); }).join(', '); }
  function learnedText(l) { return l && l.length ? ' · learned ' + learnedList(l) : ''; }
  function renderHeard() {
    var m = VS ? VS.mode : 'off', cmds = VS ? VS.commands : [], ww = wakeWord();
    txt($('vsay'), !VS || !VS.ok ? 'Voice needs faster-whisper: pip install -r requirements.txt, then restart the server.'
      : m == 'wake' ? 'Say ' + q(ww + ',') + ' then ' + cmds.map(function (c) { return q(c[1]); }).join(' · ') + ' and more (Commands). Hold to talk skips the name.'
      : m == 'ptt' ? 'Hold the button and say ' + cmds.map(function (c) { return q(c[1]); }).join(' · ') + ' and more (Commands). The name is optional.'
      : 'Voice is off. Pick Push to talk or Wake word on the left.');
    if (!hDirty) return; hDirty = false;
    if (!heard.length) { html($('vlist'), '<div class="f" style="font-size:14px;line-height:20px;padding-top:8px">Nothing heard yet.</div>'); return; }
    var o = '';
    each(heard, function (ev) {
      var l = line(ev), t = ev.text ? q(ev.text) : ev.kind == 'empty' ? '(silence)' : '';
      o += '<div class="vh"><span class="vt m">' + esc(ev.t) + '</span><span class="v1' + (ev.kind == 'noise' || ev.kind == 'nowake' ? ' f' : '') + '">' + esc(t) + '</span>' +
        '<span class="v2' + (l[0] ? ' ' + l[0] : '') + '">' + esc(l[1]) + '</span>' +
        '<span class="vms m">' + (ev.ms != null ? ev.ms + ' ms' : '') + '</span><span class="vpp" data-a="vplay" data-id="' + ev.id + '">' + A.G('▶', 'play') + '</span></div>';
    });
    html($('vlist'), o);
  }
  function renderCal() {
    each(STEPS, function (s) { tog($('vcs' + s[0]), 'cur', step == s[0]); show($('vcc' + s[0]), step == s[0]); });
    var running = VS && VS.ok && stateOf() != 'off' && stateOf() != 'error';
    // 1: mic check
    var diff = VS && VS.speech_db != null && VS.noise_db != null ? VS.speech_db - VS.noise_db : null;
    tog($('vcs1'), 'done', diff != null && diff >= 15);
    txt($('vcsb1'), diff != null ? 'speech ' + A.f0(diff) + ' dB over noise' : 'is it loud enough?');
    if (step == 1) {
      fill('vcm', running ? VS.level : -90, running ? VS.noise_db : null, running && VS.speech);
      txt($('vcmt'), running ? levels() : '');
      var v = !running ? ['', 'Listening is off: pick Push to talk or Wake word on the left first.'] : diff == null ? ['', 'Say something...']
        : diff >= 20 ? ['g', 'Good: your voice is ' + A.f0(diff) + ' dB above the room.'] : diff >= 12 ? ['a', 'OK: ' + A.f0(diff) + ' dB above the room. Closer would be more reliable.']
        : ['r', 'Too quiet: only ' + A.f0(diff) + ' dB above the room. Bring the mic closer or choose another one.'];
      txt($('vcmv'), v[1]); A.cls($('vcmv'), 'x vcv' + (v[0] ? ' ' + v[0] : ''));
    }
    // 2: quiet room
    var qr = VS && VS.quiet_result, qn = VS && VS.quiet;
    tog($('vcs2'), 'done', !!qr);
    txt($('vcsb2'), qr ? 'noise ' + db(qr.noise_db) + ' · threshold ' + qr.thr : 'so noise is ignored');
    if (step == 2) {
      tog($('vcqb'), 'dis', !!qn || !(VS && VS.ok));
      txt($('vcqb'), qn ? 'Quiet... ' + Math.ceil(qn.left) + ' s' : 'Start · 8 s');
      var t = qn ? 'Measuring. Stay quiet.' : qr ? 'Noise ' + db(qr.noise_db) + '. The loudest non-speech scored ' + qr.p99 + ' and ' + qr.starts + ' false start' + (qr.starts == 1 ? '' : 's') +
        ' happened. Speech threshold ' + (qr.thr == qr.old ? 'stays ' + qr.thr : qr.old + ' ' + A.RARR + ' ' + qr.thr) + '.' : stateOf() == 'loading' ? 'Loading the speech model first...' : '';
      txt($('vcqv'), t); A.cls($('vcqv'), 'x vcv' + (qr && !qn ? (qr.starts ? ' a' : ' g') : ''));
    }
    // 3: your voice
    var tr = VS && VS.train, sm = tr && tr.summary;
    tog($('vcs3'), 'done', !!sm);
    txt($('vcsb3'), sm ? sm.ok + '/' + sm.n + ' understood' : 'learn how it hears you');
    if (step == 3) {
      var on = !!(tr && tr.on), last = tr && tr.last;
      txt($('vcp'), on ? (stateOf() == 'loading' ? 'Loading the speech model...' : q(tr.say)) : sm ? 'Done: ' + sm.ok + ' of ' + sm.n + ' understood' : 'Press Start');
      tog($('vcp'), 'f', !on && !sm);
      txt($('vcpn'), on ? 'phrase ' + (tr.i + 1) + ' of ' + tr.n + (stateOf() == 'hearing' ? ' · hearing you' : stateOf() == 'thinking' ? ' · thinking' : '') : '');
      var lt = last ? (last.ok ? 'Understood ' : 'Not understood ') + (last.text ? q(last.text) : '') + (last.ok ? '' : ': ' + last.why) + learnedText(last.learned) : '';
      if (sm && !on) lt = (sm.learned.length ? 'Learned ' + learnedList(sm.learned) + '. ' : '') + (sm.ok == sm.n ? 'Everything was understood.' : 'Run it again, or try the phrases that failed with Push to talk.');
      txt($('vcpl'), lt); A.cls($('vcpl'), 'x vcv' + (last && on ? (last.ok ? ' g' : ' a') : ''));
      txt($('vctb'), on ? 'Stop' : sm ? 'Again' : 'Start'); tog($('vctb'), 'pr', !on && !sm); tog($('vctb'), 'dis', !(VS && VS.ok));
      show($('vcuse'), !!sm && !on && VS.mode != 'wake');
    }
  }
  function renderSet() {
    var cf = VS && VS.settings; if (!cf) return;
    each(SLD, function (s) { SL[s[0]].set(cf[s[0]]); if (SL[s[0]].drag == null) txt($('vsv_' + s[0]), sv(s, cf[s[0]])); });
    each(view.querySelectorAll('[data-a=vmodel]'), function (e) { tog(e, 'on', e.getAttribute('data-v') == cf.model); });
    var o = '', any = false, X_ = A.G('✕', 'x');
    function chip(k, a) { any = true; o += '<span class="vlr" data-a="vforget" data-k="' + esc(k) + '" data-v="' + esc(a) + '">' + esc(q(a) + ' = ' + meaning(k)) + '<span>' + X_ + '</span></span>'; }
    each(cf.wake_aliases, function (a) { chip('wake', a); });
    for (var c in cf.phrase_aliases) each(cf.phrase_aliases[c], function (a) { chip(c, a); });
    html($('vlearn'), any ? o : '<div class="f" style="font-size:13px;line-height:18px">Nothing yet. Calibrate ' + A.RARR + ' Your voice teaches it how Whisper hears you.</div>');
    show($('vforall'), any);
    tog($('vconf'), 'on', !!cf.pick_confirm);
  }
  function pct(el, left, w) {       // a bar's fill: written only when it moved
    var k = left + ',' + w; if (el._k === k) return; el._k = k; el.style.left = left + 'px'; el.style.width = w + 'px';
  }
  function two(n) { return (n < 10 ? '0' : '') + n; }
  function renderLife(cf) {
    var L = VS.life, on = !!L, mode = cf.life_mode || 'dozing';
    each(view.querySelectorAll('[data-a=vlife]'), function (e) { tog(e, 'on', on && e.getAttribute('data-m') == mode); tog(e, 'dis', !on); });
    each(view.querySelectorAll('[data-a=vqh]'), function (e) { tog(e, 'dis', !on); });
    tog($('vperch'), 'dis', !on);
    var sp = on && L.spots ? L.spots : [];
    each(SPOTS, function (n) { var e = $('vsp_' + n[0]); tog(e, 'dis', !on); tog(e, 'on', sp.indexOf(n[0]) >= 0); });
    txt($('vlplace'), 'Tudor: ' + (on && L.place && L.place != 'unknown' ? PLACE[L.place] || L.place : 'unknown'));
    var ie = cf.idle_every || 120; SL.idle_every.set(ie);
    var fast = dbg().timing ? 'NO LIMITS: 5-10 s' : cf.chatty ? 'CHATTY TEST: 20-40 s' : '';   // (life.DEBUG_IDLE_S, CHATTY_IDLE_S)
    if (SL.idle_every.drag == null) txt($('vlidl'), fast || 'about every ' + Math.round(ie) + ' s');
    A.cls($('vlidl'), 'x' + (fast ? ' vcv a' : ' m'));     // the test mode is on: in amber, in place of the interval
    tog($('vchat'), 'on', !!cf.chatty);
    var D = dbg(), noh = D.timing && !D.hand_check;
    tog($('vdbg'), 'on', !!D.timing);
    show($('vdbgh'), !!D.timing);
    if (!$('vdbgh')._arm) txt($('vdbgh'), noh ? 'Hand check: OFF' : 'Hand check: on');   // not over A.twice's "Tap again"
    $('vdbgh').style.color = noh ? '#ff6a5c' : '';
    $('vglast').style.width = D.timing ? '400px' : '588px';
    txt($('vfoot'), noh ? 'DEBUG: NO HAND CHECK, he moves with your hand in view. No limits on. STOP still works. Off at restart.'
      : D.timing ? 'DEBUG: No limits (no hush, no gaps, no quiet hours). STOP still works. Off at restart.' : FOOT);
    $('vfoot').style.color = D.timing ? '#ff6a5c' : '';      // red while any limit is off
    txt($('vqfv'), two(cf.quiet_from == null ? 0 : cf.quiet_from)); txt($('vqtv'), two(cf.quiet_to == null ? 0 : cf.quiet_to));
    var sc = on ? Math.max(-1, Math.min(1, L.score)) : 0, hw = Math.round(Math.abs(sc) * 85);
    pct($('lbh'), sc < 0 ? 85 - hw : 85, hw);
    pct($('lbe'), 0, on ? Math.round(Math.max(0, Math.min(1, L.energy)) * 170) : 0);
    pct($('lba'), 0, on ? Math.round(Math.max(0, Math.min(1, L.attention)) * 170) : 0);
    var why = !on ? 'life is not available' : L.why ? 'why still: ' + L.why : mode == 'off' ? '' : 'free to move' + (L.next != null ? ', next in about ' + Math.round(L.next) + ' s' : '');
    txt($('vlwhy'), why); A.cls($('vlwhy'), 'x' + (on && L.why ? ' vcv a' : ' f'));
    var ev = '';
    if (on) each(L.events.slice(0, 3), function (e) {
      var d = new Date(e.t * 1000), sg = /\+$/.test(e.effect) ? '+' : '-';
      ev += two(d.getHours()) + ':' + two(d.getMinutes()) + ' ' + (WHAT[e.what] || e.what) + ' (' + sg + ')\n';
    });
    txt($('vlev'), ev ? ev : on ? 'nothing yet' : '');
  }
  var AKIND = { appy_tease: 'teased him', appy_praise: 'praised him', appy_about: 'talked about him', appy_own: 'gave him an order' };
  function tnode(tag, css, text) { var e = document.createElement(tag); e.style.cssText = css; e.textContent = text; return e; }
  function renderAppy() {
    var L = VS && VS.life, on = !!L, g = on ? Math.max(0, Math.min(1, L.grudge || 0)) : 0;
    pct($('vagb'), 0, Math.round(g * 630));
    txt($('vagv'), on ? g.toFixed(2) : '');
    var st = !on ? 'life is not available' : L.why ? 'why still: ' + L.why
      : L.appy_free_in > 0 ? 'answers Appy again in about ' + Math.ceil(L.appy_free_in) + ' s (once a minute, unless Appy is answering him back)'
      : 'free to answer Appy';
    txt($('vagst'), st); A.cls($('vagst'), 'x vcv' + (on && (L.why || L.appy_free_in > 0) ? ' a' : on ? ' g' : ' f'));
    var log = on ? L.appy || [] : [], k = JSON.stringify(log);
    var box = $('vaglog'); if (box._k === k) return; box._k = k;
    while (box.firstChild) box.removeChild(box.firstChild);       // Appy's words are the model's: text nodes only
    if (!log.length) { box.appendChild(tnode('div', 'font-size:13px;line-height:18px;color:#5c5c5c', on ? 'Nothing from Appy yet.' : '')); return; }
    each(log, function (e) {
      var d = new Date(e.t * 1000), rd = e.round > 1 ? ', round ' + e.round + (e.ended ? ', he ended it' : '') : '';
      var item = tnode('div', 'padding:0 0 10px 0;margin:0 0 10px 0;border-bottom:1px solid #1e1e1e', '');
      item.appendChild(tnode('div', 'font-size:13px;line-height:18px;color:#fff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis',
        two(d.getHours()) + ':' + two(d.getMinutes()) + '  Appy ' + (AKIND[e.intent] || e.intent) + rd + '  \u2192  ' + (e.did || (e.intent == 'appy_own' ? "didn't do it" : "didn't answer"))));
      if (e.text) item.appendChild(tnode('div', 'font-size:12px;line-height:16px;color:#8a8a8a;white-space:nowrap;overflow:hidden;text-overflow:ellipsis',
        '\u201c' + e.text + '\u201d'));
      var gr = e.grudge || [0, 0], dg = gr[1] - gr[0];
      var why = (e.why || []).slice();
      why.push('grudge ' + gr[0].toFixed(2) + (Math.abs(dg) >= 0.005 ? ' \u2192 ' + gr[1].toFixed(2) : ', unchanged'));
      each(why, function (w) { item.appendChild(tnode('div', 'font-size:12px;line-height:16px;color:' + (e.did ? '#5c5c5c' : '#ffb020'), '\u00b7 ' + w)); });
      box.appendChild(item);
    });
  }
  function renderPer() {
    var cf = VS && VS.settings; if (!cf) return;
    tog($('vper'), 'on', !!cf.personality); tog($('vclap'), 'on', !!cf.dance_clap);
    each(view.querySelectorAll('[data-a=vgest]'), function (e) { tog(e, 'dis', !cf.personality); });
    each(PSLD, function (s) { SL[s[0]].set(cf[s[0]] * s[8]); if (SL[s[0]].drag == null) txt($('vsv_' + s[0]), sv(s, cf[s[0]] * s[8])); });
    var g = VS.gesture || {}, last = g.on ? 'moving...' : g.last || '';
    renderLife(cf);
    txt($('vglast'), last); A.cls($('vglast'), 'x vcv' + (g.on ? '' : /^(didn't|no room)/.test(last) ? ' a' : last ? ' g' : ''));
  }
  function renderCmds() {
    var ww = wakeWord();
    txt($('vcmdh'), 'Say ' + q(ww + ',') + ' first, or hold to talk. Amounts: ' + q('up a bit') + ', ' + q('left 3 cm') + ', ' + q('roll right 45') + '.');
    if (!cDirty) return; cDirty = false;
    if (!CAT) { html($('vcmds'), '<div class="f" style="font-size:14px;line-height:20px;padding-top:8px">Waiting for the server.</div>'); return; }
    var o = '';
    each(CAT, function (g) {
      o += '<div class="vcg">' + esc(g[0]) + '</div>';
      each(g[1], function (c) {
        var say = c[0] == 'huh' ? '(a short phrase that isn\'t a command)' : q(c[1]);
        o += '<div class="vcr"><b>' + esc(say) + '</b> <span class="d">' + A.RARR + ' ' + esc(c[2]) + '</span>' +
          (c[3].length ? '<div class="vca">also: ' + esc(c[3].map(q).join(', ')) + '</div>' : '') + '</div>';
      });
    });
    html($('vcmds'), o);
  }
  function renderMics() {
    if (!VS) return;
    var k = JSON.stringify(VS.mics) + '|' + VS.settings.mic; if (k === mKey) return; mKey = k;
    var o = '';
    each(VS.mics, function (m, i) { o += '<div class="vmr' + (m.id == VS.settings.mic ? ' on' : '') + '" data-a="vmicsel" data-id="' + esc(m.id) + '" style="top:' + (i * 52) + 'px">' + esc(m.name) + '</div>'; });
    html($('vmicl'), o);
  }
  A.onTab(function (t) { if (t == 'voice') { dirty = hDirty = cDirty = true; mKey = null; } else if (micOpen) micPick(false); });
  A.listen(function (m) {
    if (m.type == 'hello') { heard = []; hDirty = true; }
    else if (m.type == 'voice') { VS = m; dirty = true; }
    else if (m.type == 'voice_heard') {     // a command that finishes later (find, a pick) sends its entry again
      var at = -1; each(heard, function (e, i) { if (at < 0 && e.id == m.ev.id) at = i; });
      if (at >= 0) heard[at] = m.ev; else { heard.unshift(m.ev); if (heard.length > 30) heard.length = 30; }
      if (at < 0 && m.ev.kind == 'command' && m.ev.cmd == 'help') page = 'cmds';
      hDirty = dirty = true;
    }
    else if (m.type == 'voice_catalog') { CAT = m.groups; cDirty = dirty = true; }
    else return;
    A.schedule();
  });
  A.onRender(function () {
    if (!dirty) return;
    renderDot();
    if (A.tab() != 'voice') return;
    dirty = false;
    each(view.querySelectorAll('[data-a=vpage]'), function (e) { tog(e, 'on', e.getAttribute('data-p') == page); });
    show($('vpgheard'), page == 'heard'); show($('vpgcmds'), page == 'cmds'); show($('vpgcal'), page == 'cal'); show($('vpgset'), page == 'set'); show($('vpgper'), page == 'per'); show($('vpgappy'), page == 'appy');
    show($('vclr'), page == 'heard');
    renderLeft();
    if (micOpen) renderMics();
    if (page == 'heard') renderHeard();
    else if (page == 'cal') renderCal();
    else if (page == 'set') renderSet();
    else if (page == 'cmds') renderCmds();
    else if (page == 'appy') renderAppy();
    else renderPer();
  });
})();
