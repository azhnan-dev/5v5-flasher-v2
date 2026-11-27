//! 5v5 FLASHER for Linux
//!
//! A small native desktop window that replaces TOOLS FLASHER.exe
//! (OntSoftwareBroadcaster) on Linux. The window holds the settings and shows
//! the live output; the real flashing work is done by the already-tested
//! Python flasher that ships in this folder.

use eframe::egui;
use std::io::{BufRead, BufReader};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const TITLE: &str = "5v5 FLASHER - Linux";

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Job {
    Detect,
    Search,
    Backup,
    UploadXml,
    FlashWeb,
    FlashMcast,
    WaitReboot,
    Equipmode,
    Epon,
    Reboot,
    Aio,
    Full,
    Batch,
    UpportWeb,
}

impl Job {
    fn label(self) -> &'static str {
        match self {
            Job::Detect => "Deteksi modem",
            Job::Search => "Cari ONT (multicast)",
            Job::Backup => "Backup config",
            Job::UploadXml => "Upload config",
            Job::FlashWeb => "Flash firmware (web)",
            Job::FlashMcast => "Flash firmware (multicast)",
            Job::WaitReboot => "Tunggu reboot",
            Job::Equipmode => "Equip mode",
            Job::Epon => "Set mode (telnet)",
            Job::Reboot => "Reboot modem",
            Job::Aio => "Jalankan semua (AIO)",
            Job::Full => "Alur lengkap",
            Job::Batch => "Mode station (batch)",
            Job::UpportWeb => "Set mode (web)",
        }
    }

    /// Does this job change the modem? Those jobs ask for confirmation first.
    fn writes_modem(self) -> bool {
        !matches!(self, Job::Detect | Job::Search | Job::Backup)
    }

    fn args(self, a: &FlashApp) -> Vec<String> {
        let mut v = Vec::new();
        if a.host.trim() != "auto" && !a.host.trim().is_empty() {
            v.push("--host".to_string());
            v.push(a.host.trim().to_string());
        }
        match self {
            Job::Detect => v.push("detect".to_string()),
            Job::Search => {
                v.push("search".to_string());
                if !a.advanced.multicast_ip.trim().is_empty() {
                    v.push("--multicast-ip".to_string());
                    v.push(a.advanced.multicast_ip.trim().to_string());
                }
                if !a.advanced.port.trim().is_empty() {
                    v.push("--port".to_string());
                    v.push(a.advanced.port.trim().to_string());
                }
                if !a.advanced.source_ip.trim().is_empty() {
                    v.push("--source-ip".to_string());
                    v.push(a.advanced.source_ip.trim().to_string());
                }
            }
            Job::Backup => v.push("backup".to_string()),
            Job::UploadXml => {
                v.push("upload-xml".to_string());
                v.push(a.xml.trim().to_string());
            }
            Job::FlashWeb => {
                v.push("flash-web".to_string());
                v.push(a.firmware.trim().to_string());
            }
            Job::FlashMcast => {
                v.push("flash-mcast".to_string());
                v.push(a.firmware.trim().to_string());
                if !a.advanced.source_ip.trim().is_empty() {
                    v.push("--source-ip".to_string());
                    v.push(a.advanced.source_ip.trim().to_string());
                }
                if !a.advanced.frame_size.trim().is_empty() {
                    v.push("--frame-size".to_string());
                    v.push(a.advanced.frame_size.trim().to_string());
                }
            }
            Job::WaitReboot => v.push("wait-reboot".to_string()),
            Job::Equipmode => v.push("equipmode".to_string()),
            Job::Epon => {
                v.push("epon".to_string());
                v.push("--mode".to_string());
                v.push(a.uport_mode.clone());
            }
            Job::Reboot => v.push("reboot".to_string()),
            Job::Aio => v.push("aio".to_string()),
            Job::Full => {
                v.push("full".to_string());
                v.push("--xml".to_string());
                v.push(a.xml.trim().to_string());
                v.push("--bin".to_string());
                v.push(a.firmware.trim().to_string());
            }
            Job::Batch => {
                v.push("batch".to_string());
                v.push("--xml".to_string());
                v.push(a.xml.trim().to_string());
                v.push("--bin".to_string());
                v.push(a.firmware.trim().to_string());
                if a.batch_dry_run {
                    v.push("--dry-run".to_string());
                }
                if a.batch_once {
                    v.push("--once".to_string());
                }
                if !a.batch_limit.trim().is_empty() && a.batch_limit.trim() != "0" {
                    v.push("--limit".to_string());
                    v.push(a.batch_limit.trim().to_string());
                }
            }
            Job::UpportWeb => {
                v.push("upport-web".to_string());
                v.push("--mode".to_string());
                v.push(a.uport_mode.clone());
            }
        }
        v
    }
}

#[derive(Clone)]
struct Advanced {
    multicast_ip: String,
    port: String,
    source_ip: String,
    frame_size: String,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Picker {
    Firmware,
    Xml,
}

enum Msg {
    Line(String),
    Done(i32),
    Failed(String),
}

struct LogLine {
    text: String,
    tone: Tone,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Tone {
    Normal,
    Good,
    Warn,
    Bad,
    Title,
}

struct FlashApp {
    project_dir: PathBuf,
    host: String,
    firmware: String,
    xml: String,
    uport_mode: String,
    batch_dry_run: bool,
    batch_once: bool,
    batch_limit: String,
    advanced: Advanced,

    log: Vec<LogLine>,
    rx: Option<Receiver<Msg>>,
    child: Arc<Mutex<Option<Child>>>,
    running: bool,
    running_job: Option<Job>,
    status: String,
    pending: Option<Job>,
    picker: Option<Picker>,

    python: String,
}

impl FlashApp {
    fn new() -> Self {
        let project_dir = find_project_dir();
        let firmware = first_existing(&project_dir, &["2 - R022.bin", "R020.bin"])
            .unwrap_or_else(|| "2 - R022.bin".to_string());
        let xml = first_existing(&project_dir, &["defaultconfig.xml", "1_1010.xml"])
            .unwrap_or_else(|| "defaultconfig.xml".to_string());

        let mut app = Self {
            project_dir,
            host: "auto".to_string(),
            firmware,
            xml,
            uport_mode: "epon".to_string(),
            batch_dry_run: false,
            batch_once: false,
            batch_limit: String::new(),
            advanced: Advanced {
                multicast_ip: String::new(),
                port: String::new(),
                source_ip: String::new(),
                frame_size: String::new(),
            },
            log: Vec::new(),
            rx: None,
            child: Arc::new(Mutex::new(None)),
            running: false,
            running_job: None,
            status: "Siap".to_string(),
            pending: None,
            picker: None,
            python: find_python(),
        };
        app.push(
            "5v5 FLASHER untuk Linux siap. Ini pengganti TOOLS FLASHER.exe (OntSoftwareBroadcaster).",
            Tone::Title,
        );
        app.push(
            "Pilih firmware & config, lalu tekan tombol pekerjaan. Semua hasil akan tampil di panel kanan.",
            Tone::Normal,
        );
        app.push(
            format!("Folder kerja: {}", app.project_dir.display()),
            Tone::Normal,
        );
        app.push(
            format!("Python: {}", app.python),
            Tone::Normal,
        );
        app
    }

    fn push(&mut self, text: impl Into<String>, tone: Tone) {
        for line in text.into().lines() {
            let t = line.trim_end_matches('\r');
            if !t.is_empty() {
                self.log.push(LogLine {
                    text: t.to_string(),
                    tone,
                });
            }
        }
        if self.log.len() > 4000 {
            self.log.drain(0..1000);
        }
    }

    fn note(&mut self, text: impl Into<String>) {
        self.push(text, Tone::Normal);
    }

    fn error(&mut self, text: impl Into<String>) {
        self.push(text, Tone::Bad);
    }

    /// Queue a job, asking first when it can change a modem.
    fn request(&mut self, job: Job) {
        if self.running {
            self.error("Masih ada pekerjaan yang berjalan. Tunggu atau tekan Stop.");
            return;
        }
        if job.writes_modem() {
            self.pending = Some(job);
        } else {
            self.start(job);
        }
    }

    fn start(&mut self, job: Job) {
        let args = job.args(self);

        if matches!(
            job,
            Job::FlashWeb | Job::FlashMcast | Job::Full | Job::Batch
        ) && !Path::new(self.firmware.trim()).is_file()
        {
            // Allow a relative name resolved against the project folder.
            let resolved = self.project_dir.join(self.firmware.trim());
            if !resolved.is_file() {
                self.error(format!(
                    "File firmware tidak ditemukan: {}. Klik 'Pilih' atau seret file .bin ke jendela ini.",
                    self.firmware
                ));
                return;
            }
        }
        if matches!(job, Job::UploadXml | Job::Full | Job::Batch)
            && !Path::new(self.xml.trim()).is_file()
        {
            let resolved = self.project_dir.join(self.xml.trim());
            if !resolved.is_file() {
                self.error(format!(
                    "File config tidak ditemukan: {}. Klik 'Pilih' di sebelahnya.",
                    self.xml
                ));
                return;
            }
        }

        self.note(format!("$ {} {}", self.python, args.join(" ")));
        self.status = format!("Berjalan: {}", job.label());
        self.running = true;
        self.running_job = Some(job);

        let (tx, rx): (Sender<Msg>, Receiver<Msg>) = mpsc::channel();
        self.rx = Some(rx);

        let child_holder = self.child.clone();
        let dir = self.project_dir.clone();
        let python = self.python.clone();
        let child_args = args.clone();

        std::thread::spawn(move || {
            let mut cmd = Command::new(&python);
            cmd.arg("flasher.py")
                .args(&child_args)
                .current_dir(&dir)
                .env("PYTHONUNBUFFERED", "1")
                .env("PYTHONIOENCODING", "utf-8")
                .stdout(Stdio::piped())
                .stderr(Stdio::piped());

            match cmd.spawn() {
                Ok(mut child) => {
                    let stdout = child.stdout.take();
                    let stderr = child.stderr.take();
                    {
                        let mut guard = child_holder.lock().unwrap();
                        *guard = Some(child);
                    }

                    let tx_err = tx.clone();
                    if let Some(err) = stderr {
                        std::thread::spawn(move || {
                            for line in BufReader::new(err).lines().flatten() {
                                let _ = tx_err.send(Msg::Line(line));
                            }
                        });
                    }

                    if let Some(out) = stdout {
                        for line in BufReader::new(out).lines().flatten() {
                            let _ = tx.send(Msg::Line(line));
                        }
                    }

                    let code = {
                        let mut guard = child_holder.lock().unwrap();
                        match guard.as_mut() {
                            Some(c) => match c.wait() {
                                Ok(status) => status.code().unwrap_or(-1),
                                Err(_) => -1,
                            },
                            None => -1,
                        }
                    };
                    let _ = tx.send(Msg::Done(code));
                }
                Err(e) => {
                    let _ = tx.send(Msg::Failed(format!(
                        "Tidak bisa menjalankan Python ({}): {}.\nPasang Python 3 lalu coba lagi.",
                        python, e
                    )));
                }
            }
        });
    }

    fn stop(&mut self) {
        let killed = {
            let mut guard = self.child.lock().unwrap();
            match guard.as_mut() {
                Some(c) => match c.kill() {
                    Ok(_) => true,
                    Err(_) => false,
                },
                None => false,
            }
        };
        if killed {
            self.error("Pekerjaan dihentikan (Stop).");
        }
        self.status = "Dihentikan".to_string();
    }

    fn drain_messages(&mut self) {
        let rx = match self.rx.take() {
            Some(rx) => rx,
            None => return,
        };
        let mut done = None;
        loop {
            match rx.try_recv() {
                Ok(Msg::Line(line)) => {
                    let tone = tone_for(&line);
                    self.push(line, tone);
                }
                Ok(Msg::Done(code)) => {
                    done = Some(code);
                    break;
                }
                Ok(Msg::Failed(msg)) => {
                    self.error(msg);
                    done = Some(-1);
                    break;
                }
                Err(mpsc::TryRecvError::Empty) => break,
                Err(mpsc::TryRecvError::Disconnected) => {
                    done = Some(-1);
                    break;
                }
            }
        }
        if done.is_none() {
            self.rx = Some(rx);
            return;
        }
        let code = done.unwrap();
        self.running = false;
        self.running_job = None;
        let _ = self.child.lock().unwrap().take();
        if code == 0 {
            self.status = "Selesai - berhasil".to_string();
            self.push("--- Selesai (exit code 0) ---", Tone::Good);
        } else {
            self.status = format!("Selesai - kode {}", code);
            self.push(format!("--- Selesai dengan kode {} ---", code), Tone::Bad);
        }
    }

    fn handle_drops(&mut self, ctx: &egui::Context) {
        let dropped = ctx.input(|i| i.raw.dropped_files.clone());
        for file in dropped {
            if let Some(p) = file.path {
                let name = p.to_string_lossy().to_lowercase();
                if name.ends_with(".bin") {
                    self.firmware = p.to_string_lossy().to_string();
                    self.note(format!("Firmware dipilih: {}", self.firmware));
                } else if name.ends_with(".xml") {
                    self.xml = p.to_string_lossy().to_string();
                    self.note(format!("Config dipilih: {}", self.xml));
                }
            }
        }
    }

    fn file_list(&self, kind: Picker) -> Vec<PathBuf> {
        let ext = match kind {
            Picker::Firmware => "bin",
            Picker::Xml => "xml",
        };
        let mut out = Vec::new();
        if let Ok(entries) = std::fs::read_dir(&self.project_dir) {
            for e in entries.flatten() {
                let p = e.path();
                if p.is_file()
                    && p.extension()
                        .map(|x| x.to_string_lossy().eq_ignore_ascii_case(ext))
                        .unwrap_or(false)
                {
                    out.push(p);
                }
            }
        }
        out.sort();
        out
    }

    // ---------- UI ----------

    fn ui_header(&mut self, ctx: &egui::Context) {
        egui::TopBottomPanel::top("header").show(ctx, |ui| {
            ui.add_space(8.0);
            ui.horizontal(|ui| {
                ui.label(egui::RichText::new("5v5 FLASHER").size(22.0).strong());
                ui.label(egui::RichText::new("  versi Linux  ").size(13.0).weak());
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let color = if self.running {
                        egui::Color32::from_rgb(255, 196, 87)
                    } else if self.status.starts_with("Selesai - berhasil") {
                        egui::Color32::from_rgb(120, 220, 150)
                    } else {
                        egui::Color32::from_rgb(160, 190, 220)
                    };
                    ui.colored_label(color, &self.status);
                    if self.running {
                        ui.spinner();
                    }
                });
            });
            ui.label(
                egui::RichText::new("Pengganti TOOLS FLASHER.exe - menjalankan flasher.py yang sudah teruji di ONT.")
                    .size(12.0)
                    .weak(),
            );
            ui.add_space(4.0);
        });
    }

    fn ui_footer(&mut self, ctx: &egui::Context) {
        egui::TopBottomPanel::bottom("footer").show(ctx, |ui| {
            ui.add_space(4.0);
            ui.horizontal(|ui| {
                if ui.button("Salin log").clicked() {
                    let text: String = self
                        .log
                        .iter()
                        .map(|l| l.text.as_str())
                        .collect::<Vec<_>>()
                        .join("\n");
                    ctx.copy_text(text);
                }
                if ui.button("Bersihkan log").clicked() {
                    self.log.clear();
                }
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    ui.label(
                        egui::RichText::new("Pastikan PC & modem satu subnet (192.168.18.x / 192.168.100.x)")
                            .size(11.0)
                            .weak(),
                    );
                });
            });
            ui.add_space(4.0);
        });
    }

    fn ui_left(&mut self, ui: &mut egui::Ui) {
        ui.heading("Pengaturan");
        ui.add_space(4.0);

        ui.label(egui::RichText::new("Koneksi").strong());
        ui.horizontal(|ui| {
            ui.label("Modem / IP");
            ui.add(
                egui::TextEdit::singleline(&mut self.host)
                    .desired_width(150.0)
                    .hint_text("auto"),
            );
        });
        ui.label(
            egui::RichText::new("'auto' mencari modem sendiri di 192.168.18.1 / 192.168.100.1")
                .size(11.0)
                .weak(),
        );
        ui.horizontal(|ui| {
            if ui.button("Deteksi modem").clicked() {
                self.request(Job::Detect);
            }
            if ui.button("Cari ONT (Refresh)").clicked() {
                self.request(Job::Search);
            }
        });

        ui.separator();
        ui.label(egui::RichText::new("File").strong());
        ui.label("Firmware (.bin)");
        ui.horizontal(|ui| {
            ui.add(
                egui::TextEdit::singleline(&mut self.firmware)
                    .desired_width(210.0)
                    .hint_text("2 - R022.bin"),
            );
            if ui.button("Pilih").clicked() {
                self.picker = Some(Picker::Firmware);
            }
        });
        ui.label("Config (.xml)");
        ui.horizontal(|ui| {
            ui.add(
                egui::TextEdit::singleline(&mut self.xml)
                    .desired_width(210.0)
                    .hint_text("defaultconfig.xml"),
            );
            if ui.button("Pilih").clicked() {
                self.picker = Some(Picker::Xml);
            }
        });
        ui.label(
            egui::RichText::new("Bisa juga seret file .bin / .xml ke jendela ini.")
                .size(11.0)
                .weak(),
        );

        ui.separator();
        ui.label(egui::RichText::new("Pekerjaan").strong());
        ui.horizontal_wrapped(|ui| {
            let buttons = [
                ("Backup config", Job::Backup),
                ("Upload config", Job::UploadXml),
                ("Flash via web", Job::FlashWeb),
                ("Flash multicast", Job::FlashMcast),
                ("Tunggu reboot", Job::WaitReboot),
                ("Equip mode", Job::Equipmode),
            ];
            for (label, job) in buttons {
                if ui.button(label).clicked() {
                    self.request(job);
                }
            }
        });
        ui.horizontal_wrapped(|ui| {
            let buttons = [
                ("Reboot modem", Job::Reboot),
                ("Jalankan semua", Job::Aio),
                ("Alur lengkap", Job::Full),
            ];
            for (label, job) in buttons {
                if ui.button(label).clicked() {
                    self.request(job);
                }
            }
            if ui.button("Stop").clicked() {
                self.stop();
            }
        });

        ui.separator();
        ui.label(egui::RichText::new("Mode upstream").strong());
        ui.horizontal(|ui| {
            egui::ComboBox::from_id_salt("uport_mode")
                .selected_text(&self.uport_mode)
                .show_ui(ui, |ui| {
                    for m in ["epon", "gpon", "xpon", "lan1", "lan2", "lan3", "lan4"] {
                        ui.selectable_value(&mut self.uport_mode, m.to_string(), m);
                    }
                });
            if ui.button("Set via telnet").clicked() {
                self.request(Job::Epon);
            }
            if ui.button("Set via web").clicked() {
                self.request(Job::UpportWeb);
            }
        });

        ui.separator();
        ui.label(egui::RichText::new("Mode station (colok-cabut otomatis)").strong());
        ui.checkbox(&mut self.batch_dry_run, "Uji aman - backup saja (dry-run)");
        ui.checkbox(&mut self.batch_once, "Proses 1 modem lalu berhenti");
        ui.horizontal(|ui| {
            ui.label("Batasi");
            ui.add(
                egui::TextEdit::singleline(&mut self.batch_limit)
                    .desired_width(50.0)
                    .hint_text("0"),
            );
            ui.label("modem");
            if ui.button("Mulai batch").clicked() {
                self.request(Job::Batch);
            }
        });

        ui.separator();
        ui.collapsing("Lanjutan (multicast)", |ui| {
            ui.label("Dipakai tombol Cari ONT / Flash multicast");
            ui.horizontal(|ui| {
                ui.label("IP multicast");
                ui.add(egui::TextEdit::singleline(&mut self.advanced.multicast_ip).desired_width(110.0));
            });
            ui.horizontal(|ui| {
                ui.label("Port       ");
                ui.add(egui::TextEdit::singleline(&mut self.advanced.port).desired_width(110.0));
            });
            ui.horizontal(|ui| {
                ui.label("IP sumber");
                ui.add(egui::TextEdit::singleline(&mut self.advanced.source_ip).desired_width(110.0));
            });
            ui.horizontal(|ui| {
                ui.label("Ukuran frame");
                ui.add(egui::TextEdit::singleline(&mut self.advanced.frame_size).desired_width(110.0));
            });
        });
    }

    fn ui_log(&mut self, ui: &mut egui::Ui) {
        ui.horizontal(|ui| {
            ui.heading("Hasil kerja");
            if self.running {
                ui.spinner();
                if let Some(job) = self.running_job {
                    ui.label(egui::RichText::new(job.label()).color(egui::Color32::from_rgb(255, 196, 87)));
                }
            }
        });
        ui.separator();
        egui::ScrollArea::vertical()
            .auto_shrink([false, false])
            .stick_to_bottom(true)
            .show(ui, |ui| {
                ui.style_mut().visuals.extreme_bg_color = egui::Color32::from_rgb(22, 26, 32);
                for line in &self.log {
                    let color = match line.tone {
                        Tone::Normal => egui::Color32::from_rgb(205, 214, 224),
                        Tone::Good => egui::Color32::from_rgb(120, 220, 150),
                        Tone::Warn => egui::Color32::from_rgb(255, 196, 87),
                        Tone::Bad => egui::Color32::from_rgb(255, 120, 120),
                        Tone::Title => egui::Color32::from_rgb(120, 190, 255),
                    };
                    ui.add(
                        egui::Label::new(
                            egui::RichText::new(&line.text)
                                .monospace()
                                .size(12.5)
                                .color(color),
                        )
                        .wrap_mode(egui::TextWrapMode::Wrap),
                    );
                }
            });
    }

    fn ui_dialogs(&mut self, ctx: &egui::Context) {
        if self.pending.is_some() || self.picker.is_some() {
            modal_shade(ctx);
        }
        if let Some(job) = self.pending {
            let mut close = false;
            let mut go = false;
            egui::Window::new("Konfirmasi")
                .collapsible(false)
                .resizable(false)
                .anchor(egui::Align2::CENTER_CENTER, egui::Vec2::ZERO)
                .show(ctx, |ui| {
                    ui.label(format!("Jalankan: {}?", job.label()));
                    ui.label(
                        egui::RichText::new(
                            "Ini akan mengubah modem yang terhubung. Pastikan modem yang benar sudah terpasang.",
                        )
                        .size(12.0),
                    );
                    ui.add_space(8.0);
                    ui.horizontal(|ui| {
                        go = ui.button("Ya, jalankan").clicked();
                        close = ui.button("Batal").clicked();
                    });
                });
            if go {
                self.pending = None;
                self.start(job);
            } else if close {
                self.pending = None;
            }
        }

        if let Some(kind) = self.picker {
            let mut close = false;
            let mut picked: Option<String> = None;
            let title = match kind {
                Picker::Firmware => "Pilih firmware (.bin)",
                Picker::Xml => "Pilih config (.xml)",
            };
            egui::Window::new(title)
                .collapsible(false)
                .resizable(false)
                .default_width(440.0)
                .anchor(egui::Align2::CENTER_CENTER, egui::Vec2::ZERO)
                .show(ctx, |ui| {
                    ui.label(format!("Folder: {}", self.project_dir.display()));
                    ui.separator();
                    let files = self.file_list(kind);
                    egui::ScrollArea::vertical().max_height(260.0).show(ui, |ui| {
                        for p in files {
                            let name = p.file_name().unwrap_or_default().to_string_lossy().to_string();
                            if ui.button(&name).clicked() {
                                picked = Some(p.to_string_lossy().to_string());
                            }
                        }
                    });
                    ui.add_space(6.0);
                    close = ui.button("Tutup").clicked();
                });
            if let Some(path) = picked {
                match kind {
                    Picker::Firmware => self.firmware = path,
                    Picker::Xml => self.xml = path,
                }
                self.picker = None;
            } else if close {
                self.picker = None;
            }
        }
    }
}

impl eframe::App for FlashApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.handle_drops(ctx);
        self.drain_messages();
        if self.running {
            ctx.request_repaint_after(Duration::from_millis(120));
        }
        self.ui_header(ctx);
        self.ui_footer(ctx);
        egui::SidePanel::left("left")
            .default_width(390.0)
            .min_width(330.0)
            .show(ctx, |ui| {
                egui::ScrollArea::vertical().show(ui, |ui| self.ui_left(ui));
            });
        egui::CentralPanel::default().show(ctx, |ui| self.ui_log(ui));
        self.ui_dialogs(ctx);
    }
}

/// Dim the rest of the window while a dialog is open, so the person cannot
/// accidentally click a flashing button behind it.
fn modal_shade(ctx: &egui::Context) {
    egui::Area::new(egui::Id::new("modal_shade"))
        .order(egui::Order::Middle)
        .show(ctx, |ui| {
            let rect = ctx.screen_rect();
            ui.painter_at(rect)
                .rect_filled(rect, 0.0, egui::Color32::from_black_alpha(110));
            ui.allocate_rect(rect, egui::Sense::click());
        });
}

fn tone_for(line: &str) -> Tone {
    let l = line.to_lowercase();
    if l.contains("error")
        || l.contains("gagal")
        || l.contains("traceback")
        || l.contains("exception")
        || l.contains("tidak ditemukan")
    {
        Tone::Bad
    } else if l.contains("ok ")
        || l.contains("[ok]")
        || l.contains("berhasil")
        || l.contains("success")
        || l.contains("tersedia")
    {
        Tone::Good
    } else if l.trim_start().starts_with('!')
        || l.contains("perhatian")
        || l.contains("warning")
        || l.contains("peringatan")
    {
        Tone::Warn
    } else {
        Tone::Normal
    }
}

fn find_project_dir() -> PathBuf {
    if let Ok(dir) = std::env::var("FLASHER_DIR") {
        let p = PathBuf::from(dir);
        if p.join("flasher.py").is_file() {
            return p;
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        if cwd.join("flasher.py").is_file() {
            return cwd;
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(mut dir) = exe.parent().map(|p| p.to_path_buf()) {
            for _ in 0..8 {
                if dir.join("flasher.py").is_file() {
                    return dir;
                }
                if !dir.pop() {
                    break;
                }
            }
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

fn find_python() -> String {
    for name in ["python3", "python"] {
        if Command::new(name)
            .arg("-c")
            .arg("pass")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .map(|s| s.success())
            .unwrap_or(false)
        {
            return name.to_string();
        }
    }
    "python3".to_string()
}

fn first_existing(dir: &Path, names: &[&str]) -> Option<String> {
    for name in names {
        let p = dir.join(name);
        if p.is_file() {
            return Some(p.to_string_lossy().to_string());
        }
    }
    None
}

fn now_hms() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
        % 86_400;
    format!("{:02}:{:02}:{:02}", secs / 3600, (secs / 60) % 60, secs % 60)
}

#[allow(dead_code)]
fn timestamped(text: &str) -> String {
    format!("[{}] {}", now_hms(), text)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn app() -> FlashApp {
        FlashApp::new()
    }

    #[test]
    fn auto_host_does_not_add_host_flag() {
        let a = app();
        assert_eq!(Job::Detect.args(&a), vec!["detect"]);
    }

    #[test]
    fn manual_host_comes_before_subcommand() {
        let mut a = app();
        a.host = "192.168.100.1".to_string();
        a.firmware = "firmware.bin".to_string();
        assert_eq!(
            Job::FlashWeb.args(&a),
            vec!["--host", "192.168.100.1", "flash-web", "firmware.bin"]
        );
    }

    #[test]
    fn batch_flags_are_built() {
        let mut a = app();
        a.firmware = "r022.bin".to_string();
        a.xml = "default.xml".to_string();
        a.batch_dry_run = true;
        a.batch_once = true;
        a.batch_limit = "3".to_string();
        assert_eq!(
            Job::Batch.args(&a),
            vec![
                "batch", "--xml", "default.xml", "--bin", "r022.bin", "--dry-run", "--once",
                "--limit", "3"
            ]
        );
    }

    #[test]
    fn mode_jobs_pass_the_chosen_mode() {
        let mut a = app();
        a.uport_mode = "gpon".to_string();
        assert_eq!(Job::Epon.args(&a), vec!["epon", "--mode", "gpon"]);
        assert_eq!(Job::UpportWeb.args(&a), vec!["upport-web", "--mode", "gpon"]);
    }

    #[test]
    fn log_colours_are_classified() {
        assert_eq!(tone_for("Login gagal"), Tone::Bad);
        assert_eq!(tone_for("[OK] modem terdeteksi"), Tone::Good);
        assert_eq!(tone_for("sedang menunggu"), Tone::Normal);
    }

    #[test]
    fn write_jobs_need_confirmation_but_read_jobs_do_not() {
        assert!(Job::FlashWeb.writes_modem());
        assert!(Job::Batch.writes_modem());
        assert!(!Job::Detect.writes_modem());
        assert!(!Job::Backup.writes_modem());
    }
}

fn main() -> eframe::Result<()> {
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_title(TITLE)
            .with_inner_size([1160.0, 780.0])
            .with_min_inner_size([900.0, 600.0]),
        ..Default::default()
    };
    eframe::run_native(
        TITLE,
        options,
        Box::new(|_cc| Ok(Box::new(FlashApp::new()))),
    )
}
