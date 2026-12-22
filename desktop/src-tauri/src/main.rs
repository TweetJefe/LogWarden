#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod bridge;

fn main() {
    tauri::Builder::default()
        .manage(bridge::Bridge::default())
        .invoke_handler(tauri::generate_handler![bridge::desktop_request])
        .run(tauri::generate_context!())
        .expect("Could not start LogWarden");
}
