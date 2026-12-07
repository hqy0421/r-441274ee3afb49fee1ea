import { api, badge, banner, box, button, card, digits, el, empty, fileLink, input, labelled, metric,
  probeChoices, seatChoices, select, table } from './ui.mjs';
import { vectorsPlot } from './graphics.mjs';

function bandLabel(band) {
  return band[0] + '–' + band[1] + ' Hz';
}

function strip(data, selected, choose) {
  return table(['席位 · 探针频率', ...data.report.seats[0].points.map(row => row.hz + ' Hz')],
    data.report.seats.map(seat => [seat.id, ...seat.points.map(row => {
      const margin = row.error - row.tolerance;
      const active = selected?.id === seat.id && selected.hz === row.hz;
      const gap = !row.covered;
      const element = button((gap ? '缺测 ' : (row.pass ? '达标 ' : '超限 ')) + digits(margin, 3),
        () => choose(seat.id, row.hz),
        [row.pass ? 'pass-cell' : 'fail-cell', gap ? 'gap-cell' : '', active ? 'active-cell' : '']
          .join(' ').trim());
      element.setAttribute('aria-pressed', String(active));
      element.setAttribute('aria-label', seat.id + ' ' + row.hz + ' Hz ' + element.textContent +
        (gap ? '；启用端子缺测：' + row.gap_outputs.join('、') : ''));
      if (gap) element.title = '该探针上启用的 ' + row.gap_outputs.join('、') +
        ' 端子没有本席本端子的可靠采集，缺测不能按零处理';
      return element;
    })]));
}

function copyCaption(point, selected) {
  function len(pair) { return digits(Math.hypot(...pair), 5); }
  return box(metric('席位 / 探针', selected.id + ' · ' + selected.hz + ' Hz'), metric('实际幅值', len(point.actual)),
    metric('参考幅值', len(point.reference)), metric('复数距离 / 容限', digits(point.error, 5) + ' / ' + digits(point.tolerance, 5)));
}

function coverageDetail(point) {
  const rows = point.coverage.map(row => [
    row.output,
    row.enabled ? badge('探针上启用') : badge('探针上静音 · 无需补测', 'ok'),
    bandLabel(row.reliable),
    row.covered ? badge('可靠范围内', 'ok') : badge('缺测范围', 'bad'),
    row.blocking ? badge('阻断检验', 'bad') : badge('不阻断', 'ok'),
  ]);
  return [
    el('h3', '本探针各端子的可靠频带覆盖（只取本席本端子的采集，不借用其他端子）'),
    table(['输出端子', '探针电气状态', '本单元可靠频带', '频率覆盖', '检验影响'], rows),
  ];
}

export async function reportDesk(root, context) {
  const path = context.base + '/revisions/' + context.revision;
  const publicPath = context.path + '/revisions/' + context.revision;
  const model = await api(path + '/report');
  if (!context.alive()) return;
  const message = el('p', null, { role: 'status' });
  const seat = select(seatChoices(context.session));
  const hz = select(probeChoices(context.session));
  const filter = select([['all','所有判定'], ['fail','只看超限']]);
  const targets = el('div');
  const full = el('div');
  const polar = el('div');
  const itemDetails = el('div');
  const coveragePanel = el('div');
  const limitedMessage = el('p', null, { role: 'status' });
  const limitedResult = el('div');
  const count = model.summary.outliers.length;
  const gapCount = model.summary.gap_count ?? (model.report.gaps || []).length;

  function renderCoverage(report) {
    const gaps = report.gaps || [];
    if (!gaps.length) {
      coveragePanel.replaceChildren(
        box(badge('覆盖完整', 'ok')),
        el('p', '所有在探针上启用的端子，其探针频率都落在本席本输出自己记录的可靠频带内；探针上静音的端子不计缺测、无需补测。'));
      return;
    }
    const rows = gaps.map(gap => [
      gap.seat, gap.hz + ' Hz', gap.output, bandLabel(gap.reliable), badge('启用但落在缺测范围', 'bad'),
    ]);
    coveragePanel.replaceChildren(
      el('p', '有 ' + gaps.length + ' 个“席位 × 探针 × 启用端子”落在该单元的缺测范围：只采到低频的箱不能把高频当零，发布与限频签发都会被阻断。'),
      table(['席位', '探针频率', '缺测端子', '该端子可靠频带', '状态'], rows));
  }
  renderCoverage(model.report);

  const hiMax = (context.session.rate - 1) >> 1;
  const bandLo = input('number', 250, { min: 20, max: hiMax, step: 1, 'aria-label': '限频表频段下限 Hz' });
  const bandHi = input('number', 500, { min: 20, max: hiMax, step: 1, 'aria-label': '限频表频段上限 Hz' });
  const issueLimited = button('另发限频表', async () => {
    const band = [Number(bandLo.value), Number(bandHi.value)];
    if (!Number.isInteger(band[0]) || !Number.isInteger(band[1]) || band[0] < 20 || band[1] > hiMax || band[0] > band[1]) {
      banner(limitedMessage, '请填写合法的闭区间频段：下限、上限均为 20–' + hiMax + ' Hz 的整数，且下限不大于上限。', true);
      return;
    }
    issueLimited.disabled = true;
    limitedResult.replaceChildren();
    try {
      const table = await api(publicPath + '/limited-table', { band });
      const key = band[0] + '-' + band[1];
      limitedResult.replaceChildren(
        box(badge('限频表已签发', 'ok'), metric('核准频段', bandLabel(band)),
          fileLink('下载限频表 JSON（' + key + '）', publicPath + '/limited-table?band=' + key,
            'toneproof-limited-' + key + '.json')),
        el('p', '这是为完整指定频段另发的独立表，不替换全频发布表。离线合成只接受核准频段内的探针；超出时服务端会明确拒绝。'));
      banner(limitedMessage, '限频表 ' + key + ' 已签发，可通过链接下载或交给离线校对页。');
    } catch (error) {
      const blockers = error.result?.blockers;
      if (Array.isArray(blockers) && blockers.length) {
        const rows = blockers.flatMap(blocker => {
          const gaps = blocker.gaps?.length ? blocker.gaps : [{ output: '—', reliable: null }];
          return gaps.map(gap => [
            blocker.seat, blocker.hz + ' Hz', gap.output,
            gap.reliable ? bandLabel(gap.reliable) : '—',
            badge(blocker.tolerance_pass ? '数值达标但覆盖不全' : '数值超差且/或覆盖不全', 'bad'),
          ]);
        });
        limitedResult.replaceChildren(
          el('p', '指定频段 ' + band[0] + '–' + band[1] + ' Hz 内仍有探针不能支撑限频表，请补测缺测单元或调整修订的开通区间后再签发。'),
          table(['席位', '探针', '阻断端子', '可靠频带', '原因'], rows));
        banner(limitedMessage, '限频表签发被拒绝：频段内存在缺测或超差点（见清单）。', true);
      } else {
        banner(limitedMessage, error.message, true);
      }
    } finally {
      if (context.alive()) issueLimited.disabled = false;
    }
  }, 'primary');

  const release = button(model.released ? '已发布' : '发布此修订', async () => {
    release.disabled = true;
    try {
      await api(publicPath + '/release', {});
      if (context.alive()) await context.onReleased();
    } catch (error) {
      if (!context.alive()) return;
      const rejected = error.result?.report;
      if (rejected) {
        renderCoverage(rejected);
        if ((rejected.gaps || []).length) {
          banner(message, '发布被拒绝：' + rejected.gaps.length +
            ' 个启用端子的探针落在本席本端子缺测范围（见“可靠频带覆盖”清单）；请补测，或在该探针静音对应端子。', true);
        } else {
          banner(message, '仍有席位探针超限，发布被拒绝。', true);
        }
      } else {
        banner(message, error.message, true);
      }
    } finally { if (context.alive()) release.disabled = model.released; }
  }, 'primary');
  release.disabled = model.released;
  const showListen = button('打开当前修订的试听', () => context.choose('listen'));
  const files = fileLink('下载达标对照 CSV', path + '/seats.csv', 'toneproof-seats.csv');
  const verdict = model.report.pass ? '全部达标' : (gapCount && !count ? '覆盖缺测阻断' : '仍有超限');
  const summary = box(metric('整体判定', verdict),
    metric('核对点数', model.summary.count), metric('超限点数', count), metric('覆盖缺测点', gapCount));
  const info = box(labelled('席位', seat), labelled('探针', hz), labelled('点表筛选', filter));
  const rows = model.channels.map(row => [row.output, row.polarity, row.delay, digits(row.delay_ms, 4),
    row.enabled.join('、') || '静音', row.off.join('、') || '无']);
  const limitedCard = card('另发完整频段限频表',
    el('p', '对当前第 ' + context.revision + ' 稿，可单独签发一张只含核准频段的限频表；签发要求频段内每个探针在每个席位上的启用端子都有本单元可靠覆盖且数值达标。'),
    box(labelled('频段下限 Hz', bandLo), labelled('频段上限 Hz', bandHi), issueLimited),
    limitedMessage, limitedResult);
  root.replaceChildren(card('第 ' + context.revision + ' 稿核对', summary,
    box(release, showListen, files), message),
    card('可靠频带覆盖与缺测阻断', coveragePanel),
    card('席位达标矩阵（格内同时标注数值判定与缺测）', targets, info, full),
    card('相干叠加复平面', itemDetails, polar),
    card('逐路实际配置',
      table(['端子', '极性', '新增样本', '延时 ms', '开通 Hz', '静音 Hz'], rows)),
    limitedCard);
  if (count) {
    seat.value = model.summary.outliers[0].seat;
    hz.value = model.summary.outliers[0].hz;
  } else if ((model.report.gaps || []).length) {
    seat.value = model.report.gaps[0].seat;
    hz.value = model.report.gaps[0].hz;
  }
  let loading = 0;
  function showTable() {
    const object = model.report.seats.find(row => row.id === seat.value);
    const rows = object.points.filter(row => filter.value !== 'fail' || !row.pass).map(row => [
      button(row.hz + ' Hz', () => { hz.value = row.hz; display(); }), digits(row.error, 6), digits(row.tolerance, 6),
      badge(row.pass ? '达标' : '超限', row.pass ? 'ok' : 'bad'),
      row.covered ? badge('覆盖完整', 'ok') : badge('缺测 ' + row.gap_outputs.join('、'), 'bad'),
    ]);
    full.replaceChildren(table(['探针', '绝对误差', '容限', '数值判定', '可靠覆盖'], rows, '这个席位没有超限的探针。'));
  }
  async function display() {
    const ticket = ++loading;
    const selected = { id: seat.value, hz: Number(hz.value) };
    targets.replaceChildren(strip(model, selected, (id, value) => {
      seat.value = id;
      hz.value = value;
      display();
    }));
    showTable();
    const source = model.report.seats.find(item => item.id === selected.id).points.find(row => row.hz === selected.hz);
    itemDetails.replaceChildren(copyCaption(source, selected), ...coverageDetail(source));
    polar.replaceChildren(empty('读取矢量…'));
    try {
      const query = new URLSearchParams({ seat: selected.id, hz: selected.hz });
      const data = await api(path + '/vector?' + query);
      if (ticket !== loading || !context.alive()) return;
      const lines = data.ordered.map(row => [row.output, digits(row.shape.magnitude, 5), digits(row.shape.angle_deg, 2),
        digits(row.shape.real, 5), digits(row.shape.imag, 5)]);
      const measured = data.actual.angle_deg;
      const expected = data.reference.angle_deg;
      const angles = box(
        metric('实际总相角', measured == null ? '静音' : digits(measured, 2) + '°'),
        metric('参考相角', expected == null ? '静音' : digits(expected, 2) + '°'),
      );
      const verdict = badge(data.pass ? '叠加结果在容限内' : '叠加结果超出容限', data.pass ? 'ok' : 'bad');
      polar.replaceChildren(box(verdict), angles, vectorsPlot(data), el('p', '末端为实际叠加值，参考点周围的圆表示容限。'),
        table(['贡献端子', '幅值', '相角 °', '实部', '虚部'], lines));
    } catch (error) { if (ticket === loading && context.alive()) banner(message, error.message, true); }
  }
  seat.addEventListener('change', display);
  hz.addEventListener('change', display);
  filter.addEventListener('change', showTable);
  await display();
}
