# Evidence: bagaimana "Search" bekerja di `TOOLS FLASHER.exe`

Analisis statis (tanpa menjalankan biner) memakai **REA 6.7.0 + Ghidra 12.1.4**.

## Target

| Item | Nilai |
|---|---|
| File | `flasher/TOOLS FLASHER.exe` |
| SHA-256 | `5006a9d3597c00d52d71e0c0ba01daa59bfa6adc4f49a359fe6308f29cc0c48d` |
| Format | PE32, x86, 11 segmen, 22.601 prosedur, 3.754 string |
| Internal name | `OntSoftwareBroadcaster.EXE` / `ONT brxace FLASHER 2021` |
| Evidence inventory | `binary_overview`, `search_strings` `ev_4f059ddf7d44b0ce5d78e4240ab1da2f7fe6abb37275d98c18f95e2be8fc4c40` |

## Identifikasi fitur "Search"

String di resource dialog (UTF-16, `.rsrc`) menunjukkan UI berikut:

```
ONT brxace FLASHER 2021 / FLASH / Network Card: / Multicast IP:
ONT version / Frame size: / number frames / Interval:
Start / Stop / Browse / Refresh / Network Configuration / Config / ONT's
Multicast configuration
```

Jadi "search" = tombol **Refresh** yang mengisi daftar **ONT's** melalui
**multicast**, bukan pencarian teks. Ini konsisten dengan README proyek yang
menyebut port Python ini dibuat "tanpa UDP multicast".

## Rantai bukti

### 1. Pemilihan kartu jaringan — `FUN_00436ac0` (`OntSoftwareBroadcasterDlg.cpp`)

Evidence: `ev_37c47ee3cd0936d60b116cf999884c5c38b5f926bc2d69f85eaf7813d7aee104`

Potongan dekompilasi:

```c
SendMessageW(hwndList, 0x14b, 0, 0);
iVar3 = GetAdaptersInfo(0, &local_2c);
...
local_28 = _malloc(local_2c);
GetAdaptersInfo(local_28, &local_2c);
do {
  ...
  FUN_00402540(&local_18, L"IP:%s %s", local_20, local_14);
  wParam = SendMessageW(hwndList, 0x14a, wParam, (LPARAM)local_18);
  ...
  iVar3 = FUN_005ddaa0(piVar5, "192.168.");   // <-- prioritas 192.168.*
  if (iVar3 != 0) { local_30 = wParam; }
} while (...);
SendMessageW(hwndList, 0x14e, local_30, 0);   // <-- pilih adapter default
```

**Kesimpulan:** enumerasi `GetAdaptersInfo`, tampilkan `IP:%s %s`, lalu
prioritaskan alamat yang diawali `192.168.` sebagai sumber broadcast.

String pendukung: `"192.168."` @ `0x63b2cc`, `"IP:%s %s"` @ `0x63b2d8`,
xref `ev_8bcbcf5055b9f48352dfde9b983ecc3ffcf171115719d75933456e47512d57d7`.

### 2. Format packet kontrol — `FUN_00406bb0` (`WapPackageParser.cpp`)

Evidence: `ev_704a2c223cb671bb1dd730bf835865651f6f31e2012cc672283e281c05654eef`

```c
_memset(out, 0, 0xf4);
*out = 0x57415050;              // "WAPP" @ +0x00
out[0x12] = 1;                  // @ +0x48
out[0x14] = version_num;        // @ +0x50
out[0x15] = ...;                // @ +0x54
_strncpy((char *)(out + 0x16), version_string, 0x3f);   // @ +0x58 (64 B)
_strncpy((char *)(out + 0x28),
         "This is a multicast wap package control info packet.", 0x3f); // @ +0xa0 (64 B)
out[0x38] = frames;             // @ +0xe0
out[0x39] = frame_size;         // @ +0xe4
out[0x3c] = 0x43454e44;         // "ENDC" @ +0xf0
```

**Kesimpulan:** packet kontrol tepat **244 byte (0xf4)**, diawali `WAPP`,
diakhiri `ENDC`, dengan deskripsi tetap di offset `0xa0`.

### 3. Pengiriman berulang — `FUN_00404ef0` (`CtlPacketSender.cpp`)

Evidence: `ev_b3394c3a73fbf35e20e98498265185dc66ec944ab95dfff1de28c3d4af9ebef3`

```c
local_40 = *(DWORD *)(param_1 + 4);     // interval
if (local_40 == 0) local_40 = 1000;    // default 1000 ms
...
do {
  Ordinal_21(sock, 0xffff, 0x20, &local_3c, 4);   // setsockopt multicast
  uStack_30 = 2;                                   // AF_INET
  uStack_32 = Ordinal_9(0x1add);                    // htons(port)
  Ordinal_20(sock, param_1 + 8, 0xf4, 0, addr, 0x10);  // sendto, 244 byte
  Sleep(local_40);
} while (true);
```

Evidence thread pembuatnya: `FUN_00405190` (`CreateThread(..., FUN_00404ef0, ...)`).

**Kesimpulan:** packet 244 byte dikirim lewat UDP multicast berulang setiap
interval (default 1000 ms). Alamat grup dan port berasal dari konfigurasi UI.

### 4. Penerimaan balasan — `FUN_00403000` (`MachineManage.cpp`)

Evidence: `ev_09e3a826023d797b9ac2462d9ec8f9713acb29cdc649ca635170dd6fb9f39fcf`

```c
iVar6 = Ordinal_17(sock, buf, 0xfc, 0, from, ...);   // recvfrom, maks 252 byte
if ((local_168 == 0x57415050) && (iStack_114 == 0x43454e44)) {  // WAPP + ENDC
   ... FUN_00403a80 / FUN_00403f70 ...               // ekstrak MAC/info ONT
} else {
   OutputDebugStringW(L"CMachineManage----Magic\r\n");
}
```

String pendukung: `"CMachineManage----RecvPacket:0x%x\r\n"` @ `0x680db8`,
`"CMachineManage----Magic\r\n"` @ `0x680e00`, format MAC
`"%02X:%02X:%02X:%02X:%02X:%02X"` @ `0x63ac6c`.

**Kesimpulan:** balasan diverifikasi lepas magic `WAPP`/`ENDC`, lalu IP/MAC/versi
diolah dan dimasukkan ke daftar ONT.

### 5. Service & konfigurasi — `FUN_00402890` (`OntSoftwareBroadcasterService.cpp`)

Evidence: `ev_87e883174d3490cf05a3d43a25a4781c2b3bde6ba40387504a853e35fe6381dc`

```c
FUN_00406bb0();                 // build control packet
_strncpy((char *)(cfg + 100), "8888888888", 0x3f);
if (FUN_00405190() == 0) {      // start control sender thread
  if (FUN_004056a0() == 0) {    // start data sender thread
    if (FUN_00403650() == 0) {  // start machine manage service
      FUN_004017e0("Service Started!ID[0x%x] VERSION[%s], SIP[%s] DIP[%s] "
                   "FRSIZE[%d] FRINTERV[%dMS], PKSIZE[%d] PKCRC[0x%x].", ...);
    }
  }
}
```

String pendukung: error handler `FUN_00438430` dengan pesan
`"Start control packet sender error!"`, `"Start data packet sender error!"`,
`"Start machine manage service error!"`,
`"Some input error!\nMay be netcard or multicast address not available."`
(evidence `ev_79f0de09f142d39886ae1539dbe65a9be3bd82a7a9e1eb07a3388f7b9eac78f5`).

**Kesimpulan:** saat Start, biner menjalankan tiga thread (control sender, data
sender, machine manager) dengan parameter SIP/DIP/frame size/interval/packet
size/CRC yang bisa diatur pengguna.

## Ringkasan alur

```
[Refresh/Start]
   └─ GetAdaptersInfo() ──> pilih IP 192.168.x.x (FUN_00436ac0)
   └─ WapPackageParser ───> packet 244B: WAPP ... [version][desc][frames][size] ... ENDC
   └─ CtlPacketSender ────> UDP multicast ke DIP:port tiap ~1000 ms
   └─ MachineManage ──────> recvfrom() ──> cek WAPP/ENDC ──> IP/MAC/versi ──> daftar ONT's
```

## Keterbatasan bukti

* REA/Ghidra hanya melihat string yang terdefinisi sebagai data; caption dialog
  (UTF-16 di `.rsrc`) dibaca langsung dari bytes file, bukan dari inventory
  string Ghidra.
* Nilai **multicast IP/port default** tidak ada sebagai literal di biner
  (disimpan di UI/registry). Implementasi Python memakai default sendiri dan
  menjadikannya opsi CLI. Port `4891` (0x131b) adalah konstanta yang memang
  terlihat di struktur service; ini bukan bukti bahwa itu port multicast.
* Dekompilasi adalah pseudocode Ghidra, bukan source asli. Nama fungsi `FUN_...`
  otomatis; nama modul diambil dari string path sumber yang tertanam.
* Tidak ada biner yang dijalankan, tidak ada packet yang ditangkap dari jaringan.
  Ini adalah analisis statis murni.
