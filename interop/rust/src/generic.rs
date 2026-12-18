// Parse without lossy map insertion or conversion of number tokens to f64.
use serde::de::{self, Deserialize, Deserializer, MapAccess, SeqAccess, Visitor};
use serde_json::{Map, Value};
use std::{fmt, fs, io, process::ExitCode};

struct Portable(Value);
struct Reader;

impl<'de> Deserialize<'de> for Portable {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        d.deserialize_any(Reader).map(Portable)
    }
}
impl<'de> Visitor<'de> for Reader {
    type Value = Value;
    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("portable Entity JSON")
    }
    fn visit_i64<E: de::Error>(self, n: i64) -> Result<Value, E> {
        if n.unsigned_abs() >= 1 << 53 {
            return Err(E::custom("unsafe integer"));
        }
        Ok(n.into())
    }
    fn visit_u64<E: de::Error>(self, n: u64) -> Result<Value, E> {
        if n >= 1 << 53 {
            return Err(E::custom("unsafe integer"));
        }
        Ok(n.into())
    }
    fn visit_bool<E>(self, b: bool) -> Result<Value, E> {
        Ok(b.into())
    }
    fn visit_str<E>(self, s: &str) -> Result<Value, E> {
        Ok(s.into())
    }
    fn visit_unit<E>(self) -> Result<Value, E> {
        Ok(Value::Null)
    }
    fn visit_seq<S: SeqAccess<'de>>(self, mut seq: S) -> Result<Value, S::Error> {
        let mut xs = vec![];
        while let Some(Portable(x)) = seq.next_element()? {
            xs.push(x);
        }
        Ok(Value::Array(xs))
    }
    fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Value, M::Error> {
        let mut fields = Map::new();
        while let Some((k, Portable(x))) = map.next_entry::<String, Portable>()? {
            if fields.insert(k, x).is_some() {
                return Err(de::Error::custom("duplicate key"));
            }
        }
        Ok(Value::Object(fields))
    }
}

// Apply create defaults or collect patch values exactly as the reference record() does.
fn write(contract: &Value, wire: &Value) -> Option<Value> {
    let input = wire.as_object()?;
    let mode = contract.get("mode")?.as_str()?;
    if mode != "create" && mode != "patch" {
        return None;
    }
    let mut pending: Vec<&String> = input.keys().collect();
    let mut result = Map::new();
    for field in contract.get("fields")?.as_array()? {
        let key = field.get("key")?.as_str()?;
        let value = if let Some(v) = input.get(key) {
            pending.retain(|k| k.as_str() != key);
            v.clone()
        } else if mode == "patch" {
            continue;
        } else if field.get("fill").and_then(Value::as_str) == Some("default") {
            field.get("default")?.clone()
        } else {
            return None;
        };
        let validator = jsonschema::validator_for(field.get("schema")?).ok()?;
        if !validator.is_valid(&value) {
            return None;
        }
        result.insert(key.to_string(), value);
    }
    pending.is_empty().then_some(Value::Object(result))
}

pub fn exchange(path: std::ffi::OsString) -> ExitCode {
    let Ok(Portable(record)) = serde_json::from_reader(io::stdin()) else {
        return ExitCode::FAILURE;
    };
    let Ok(schema) = fs::read(path).map(|b| serde_json::from_slice::<Value>(&b)) else {
        return ExitCode::from(2);
    };
    let Ok(schema) = schema else {
        return ExitCode::from(2);
    };
    let output = if schema.get("mode").is_some() {
        match write(&schema, &record) {
            Some(result) => result,
            None => return ExitCode::FAILURE,
        }
    } else {
        let Ok(validator) = jsonschema::validator_for(&schema) else {
            return ExitCode::from(2);
        };
        if !validator.is_valid(&record) {
            return ExitCode::FAILURE;
        }
        record
    };
    if serde_json::to_writer(io::stdout(), &output).is_err() {
        return ExitCode::from(2);
    }
    ExitCode::SUCCESS
}
