use reader_native_transcript::snapshot_backend;
use serde_json::json;
use std::path::Path;
fn main() {
    let args: Vec<_> = std::env::args().collect();
    let result = if args.len() == 4 && args[1] == "refresh" {
        snapshot_backend::refresh(Path::new(&args[2]), &args[3], &|| false)
    } else {
        Err("usage: snapshot-backend refresh HOME PROJECT".into())
    };
    match result {
        Ok(ticket) => println!("{ticket}"),
        Err(e) => {
            eprintln!("{}", json!({"status":"failed","error":e.to_string()}));
            std::process::exit(1);
        }
    }
}
