//! stdin：一連串 [壓縮大小 u32][原始大小 u32][壓縮資料]；stdout：解開的資料依序相接。任何一塊失敗就以錯誤碼結束。
use std::io::{Read, Write};

fn word(b: &[u8], at: usize) -> Option<usize> {
    Some(u32::from_le_bytes(b.get(at..at + 4)?.try_into().ok()?) as usize)
}

fn unpack(b: &[u8]) -> Option<Vec<u8>> {
    let (mut at, mut out) = (0, Vec::new());
    while at < b.len() {
        let (packed, size) = (word(b, at)?, word(b, at + 4)?);
        at += 8;
        let mut block = vec![0u8; size];
        let done = oozextract::Extractor::new().read_from_slice(b.get(at..at + packed)?, &mut block).ok()?;
        if done != size {
            return None;
        }
        out.extend(block);
        at += packed;
    }
    Some(out)
}

fn main() -> std::io::Result<()> {
    let mut b = Vec::new();
    std::io::stdin().read_to_end(&mut b)?;
    match unpack(&b) {
        Some(out) => std::io::stdout().write_all(&out),
        None => std::process::exit(1),
    }
}
