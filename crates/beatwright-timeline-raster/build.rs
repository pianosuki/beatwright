fn main() {
    let target = std::env::var("TARGET").expect("Cargo target triple");
    if target == "x86_64-unknown-linux-gnu" {
        println!("cargo:rustc-link-arg=-Wl,--wrap=atan2f");
        println!("cargo:rustc-link-arg=-Wl,--wrap=acosf");
    }
}
