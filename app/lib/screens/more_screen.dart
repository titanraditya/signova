import 'package:flutter/material.dart';

import '../state/app_scope.dart';
import '../ui/tokens.dart';
import '../ui/widgets.dart';
import '../widgets/glove_status_bar.dart';
import 'history_screen.dart';
import 'home_shell.dart';
import 'model_check_screen.dart';

/// "Lainnya": history (spec §3.7) + settings (§3.8).
class MoreScreen extends StatelessWidget {
  const MoreScreen({super.key});

  @override
  Widget build(BuildContext context) {
    final app = AppScope.of(context);
    final s = app.settings;
    final t = SignovaTokens.of(context);

    Widget group(List<Widget> rows) => NeuBox(
      padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 4),
      child: Column(children: rows),
    );
    Widget value(String v) => Text(
      v,
      style: TextStyle(fontFamily: fontMono, fontSize: 12.5, fontWeight: FontWeight.w600, color: t.deep),
    );

    return SafeArea(
      bottom: false,
      child: ListenableBuilder(
        listenable: s,
        builder: (context, _) => ListView(
          padding: const EdgeInsets.fromLTRB(20, 0, 20, tabBarClearance),
          children: [
            const PageHeader(
              padding: EdgeInsets.fromLTRB(0, 12, 0, 0),
              title: 'Lainnya',
              subtitle: 'Riwayat & pengaturan',
              trailing: [GloveStatusChip(compact: true)],
            ),
            const SectionTitle('Riwayat'),
            const _HistorySummary(),
            const SectionTitle('Tampilan'),
            group([
              SettingRow(
                label: 'Ukuran teks',
                trailing: value('${(s.textScale * 100).round()}%'),
                below: Slider(value: s.textScale, min: 0.8, max: 1.6, divisions: 8, onChanged: (v) => s.textScale = v),
              ),
              SettingRow(
                label: 'Kontras tinggi',
                hint: 'Tanpa bayangan lembut, garis tegas',
                trailing: Switch(value: s.highContrast, onChanged: (v) => s.highContrast = v),
              ),
              SettingRow(
                label: 'Getar saat lawan bicara membalas',
                last: true,
                trailing: Switch(value: s.vibrate, onChanged: (v) => s.vibrate = v),
              ),
            ]),
            const SectionTitle('Suara'),
            group([
              SettingRow(
                key: const Key('speak_letters_now'),
                label: 'Ucapkan huruf langsung',
                hint: 'Tiap huruf diucapkan begitu dikenali. Mati: huruf dikumpulkan dulu, kata yang dieja '
                    'diucapkan setelah berhenti mengeja.',
                trailing: Switch(value: s.speakLettersNow, onChanged: (v) => s.speakLettersNow = v),
              ),
              SettingRow(
                key: const Key('stt_offline'),
                label: 'Dengarkan hanya offline',
                hint: 'Suara lawan bicara tidak dikirim ke internet. Perlu bahasa Indonesia offline terpasang di HP.',
                trailing: Switch(value: s.sttOffline, onChanged: (v) => s.sttOffline = v),
              ),
              SettingRow(
                label: 'Kecepatan suara HP',
                hint: 'Suara keluar dari speaker wristband. HP hanya cadangan saat wristband tidak tersambung.',
                last: true,
                trailing: IconButton(
                  tooltip: 'Coba suara',
                  icon: Icon(Icons.play_circle_fill_rounded, color: t.blue, size: 30),
                  onPressed: () => app.speaker.speak('Halo'),
                ),
                below: Slider(
                  value: s.speechRate,
                  min: 0.2,
                  max: 0.9,
                  divisions: 7,
                  onChanged: (v) {
                    s.speechRate = v;
                    app.speaker.rate = v;
                  },
                ),
              ),
            ]),
            const SectionTitle('Pengenalan'),
            group([
              SettingRow(
                label: 'Langsung diucapkan',
                hint: 'Jika keyakinan sistem setinggi ini',
                trailing: value('min. ${(s.speakThreshold * 100).round()}%'),
                below: Slider(
                  key: const Key('speak_threshold'),
                  value: s.speakThreshold,
                  min: 0.5,
                  max: 0.99,
                  divisions: 49,
                  onChanged: (v) {
                    s.speakThreshold = v;
                    if (s.confirmThreshold > v) s.confirmThreshold = v;
                  },
                ),
              ),
              SettingRow(
                label: 'Tanya dulu (YA / BUKAN)',
                hint: 'Di bawahnya: tidak diucapkan',
                trailing: value('min. ${(s.confirmThreshold * 100).round()}%'),
                below: Slider(
                  value: s.confirmThreshold,
                  min: 0.2,
                  max: 0.99,
                  divisions: 79,
                  onChanged: (v) => s.confirmThreshold = v > s.speakThreshold ? s.speakThreshold : v,
                ),
              ),
              SettingRow(
                label: 'Batas waktu konfirmasi',
                trailing: value('${s.confirmTimeoutS.toStringAsFixed(0)} dtk'),
                below: Slider(
                  value: s.confirmTimeoutS,
                  min: 2,
                  max: 10,
                  divisions: 8,
                  onChanged: (v) => s.confirmTimeoutS = v,
                ),
              ),
              SettingRow(
                label: 'Kandidat sebelum ditahan',
                below: Padding(
                  padding: const EdgeInsets.only(top: 10),
                  child: SegControl<int>(
                    values: const [1, 2, 3],
                    labels: const ['1', '2', '3'],
                    selected: s.maxCandidates.clamp(1, 3),
                    onChanged: (v) => s.maxCandidates = v,
                  ),
                ),
              ),
              SettingRow(
                label: 'Kembalikan nilai bawaan',
                last: true,
                trailing: Icon(Icons.restart_alt_rounded, color: t.blue),
                onTap: s.resetRecognition,
              ),
            ]),
            const SectionTitle('Data & perangkat'),
            group([
              SettingRow(
                label: 'Simpan rekaman untuk personalisasi',
                hint: 'Gerakan saat koreksi & latihan, hanya di HP ini',
                trailing: Switch(value: s.dataConsent, onChanged: (v) => s.dataConsent = v),
              ),
              SettingRow(
                label: 'Smart ring, wristband & kalibrasi',
                last: true,
                trailing: Icon(Icons.chevron_right_rounded, color: t.muted),
                onTap: () => openGloveScreen(context),
              ),
            ]),
            const SectionTitle('Pengembang'),
            group([
              SettingRow(
                label: 'Mode pengembang',
                hint: 'Panel simulasi di layar Bicara',
                trailing: Switch(value: s.developerMode, onChanged: (v) => s.developerMode = v),
              ),
              SettingRow(
                key: const Key('open_model_check'),
                label: 'Cek model',
                hint: 'Bandingkan hasil ONNX di HP dengan Python',
                trailing: Icon(Icons.chevron_right_rounded, color: t.muted),
                onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const ModelCheckScreen())),
              ),
              SettingRow(
                label: 'Tampilkan perkenalan lagi',
                trailing: Icon(Icons.chevron_right_rounded, color: t.muted),
                onTap: () => s.onboardingDone = false,
              ),
              SettingRow(
                label: 'Tentang Signova',
                last: true,
                trailing: value('v0.1.0'),
                onTap: () => showAboutDialog(
                  context: context,
                  applicationName: 'Signova',
                  applicationVersion: '0.1.0',
                  children: const [Text('Penerjemah BISINDO dari smart ring & wristband (IMU). Semua pemrosesan di HP.')],
                ),
              ),
            ]),
          ],
        ),
      ),
    );
  }
}

class _HistorySummary extends StatelessWidget {
  const _HistorySummary();

  @override
  Widget build(BuildContext context) {
    final store = AppScope.of(context).history;
    final t = SignovaTokens.of(context);
    if (store == null) return const SizedBox.shrink();
    return ListenableBuilder(
      listenable: store,
      builder: (context, _) {
        final sessions = store.sessions;
        final latest = sessions.isEmpty ? null : sessions.first;
        return GestureDetector(
          key: const Key('open_history'),
          onTap: () => openHistory(context),
          child: NeuBox(
            child: Row(
              children: [
                Container(
                  width: 44,
                  height: 44,
                  decoration: BoxDecoration(
                    color: t.blue.withValues(alpha: 0.08),
                    borderRadius: BorderRadius.circular(14),
                  ),
                  child: Icon(Icons.history_rounded, color: t.blue),
                ),
                const SizedBox(width: 14),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        latest == null ? 'Belum ada percakapan tersimpan' : '${sessions.length} percakapan tersimpan',
                        style: TextStyle(fontWeight: FontWeight.w800, color: t.ink),
                      ),
                      Text(
                        latest == null
                            ? 'Percakapan di layar Bicara tersimpan otomatis, hanya di HP ini.'
                            : 'Terakhir ${formatDate(latest.end)}',
                        style: TextStyle(fontSize: 12.5, color: t.muted, fontWeight: FontWeight.w600),
                      ),
                    ],
                  ),
                ),
                Icon(Icons.chevron_right_rounded, color: t.muted),
              ],
            ),
          ),
        );
      },
    );
  }
}
