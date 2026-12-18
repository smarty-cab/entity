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
    let Ok(validator) = jsonschema::validator_for(&schema) else {
        return ExitCode::from(2);
    };
    if !validator.is_valid(&record) {
        return ExitCode::FAILURE;
    }
    if serde_json::to_writer(io::stdout(), &record).is_err() {
        return ExitCode::from(2);
    }
    ExitCode::SUCCESS
}
