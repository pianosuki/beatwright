use std::{env, fs::File, io::Read};

fn bounded(path: &str) -> Result<Vec<u8>, String> {
    let file = File::open(path).map_err(|e| e.to_string())?;
    let mut bytes = Vec::new();
    file.take(8_388_609)
        .read_to_end(&mut bytes)
        .map_err(|e| e.to_string())?;
    if bytes.len() > 8_388_608 {
        return Err("resource_limit: input bytes".into());
    }
    Ok(bytes)
}

fn main() {
    let args: Vec<_> = env::args().collect();
    if args.len() != 3 {
        eprintln!("usage: beatwright-evaluator PLAN.json BATCH.json");
        std::process::exit(2);
    }
    let result = bounded(&args[1]).and_then(|plan| {
        bounded(&args[2]).and_then(|batch| beatwright_evaluator::evaluate_json(&plan, &batch))
    });
    match result {
        Ok(bytes) => println!("{}", String::from_utf8_lossy(&bytes)),
        Err(error) => {
            eprintln!("{error}");
            std::process::exit(1);
        }
    }
}
