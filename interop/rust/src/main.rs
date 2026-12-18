mod generic;
use serde::{Deserialize, Serialize};
use std::{
    env,
    io::{self, Read},
    process::ExitCode,
};

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Field {
    name: String,
    #[serde(rename = "type")]
    kind: String,
}

// A separate, closed wire type for each side of the migration. Decoding
// directly into a struct also rejects duplicate keys before building a map.
macro_rules! exchange {
    ($text:ident) => {{
        #[derive(Serialize, Deserialize)]
        #[serde(rename_all = "camelCase", deny_unknown_fields)]
        struct Form {
            id: i64,
            version: i64,
            $text: String,
            fields_json: Vec<Field>,
        }
        let mut raw = Vec::new();
        if io::stdin().read_to_end(&mut raw).is_err() {
            return ExitCode::from(2);
        }
        let Ok(form) = serde_json::from_slice::<Form>(&raw) else {
            return ExitCode::FAILURE;
        };
        let range = 1..=(1_i64 << 53) - 1;
        if !range.contains(&form.id) || !range.contains(&form.version) || form.$text.contains('\0')
        {
            return ExitCode::FAILURE;
        }
        // Serde also accepts positional arrays for derived structs. Reject
        // that shape at both levels, after the typed duplicate-key check.
        let Ok(original) = serde_json::from_slice::<serde_json::Value>(&raw) else {
            return ExitCode::FAILURE;
        };
        if !original.is_object()
            || original["fieldsJson"]
                .as_array()
                .is_none_or(|xs| xs.iter().any(|v| !v.is_object()))
        {
            return ExitCode::FAILURE;
        }
        match serde_json::to_writer(io::stdout(), &form) {
            Ok(()) => ExitCode::SUCCESS,
            Err(_) => ExitCode::from(2),
        }
    }};
}

fn main() -> ExitCode {
    if let Some(path) = env::var_os("ENTITY_RECORD_SCHEMA") {
        return generic::exchange(path);
    }
    if env::var("ENTITY_EXCHANGE_PHASE").as_deref() == Ok("after") {
        exchange!(caption)
    } else {
        exchange!(title)
    }
}
