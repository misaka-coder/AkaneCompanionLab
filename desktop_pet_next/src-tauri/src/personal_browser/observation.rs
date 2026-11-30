//! Model-facing views of one immutable accessibility capture.
use serde_json::{json, Value};

#[derive(Clone, Copy, PartialEq, Eq)]
pub(super) enum View {
    Snapshot,
    Elements,
    Text,
}

impl View {
    pub fn for_action(action: &str) -> Self {
        match action {
            "elements" => Self::Elements,
            "read_text" => Self::Text,
            _ => Self::Snapshot,
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::Snapshot => "snapshot",
            Self::Elements => "elements",
            Self::Text => "read_text",
        }
    }
}

fn control(node: &Value) -> bool {
    matches!(
        node["role"].as_str(),
        Some(
            "link"
                | "button"
                | "textbox"
                | "searchbox"
                | "combobox"
                | "checkbox"
                | "radio"
                | "switch"
                | "slider"
                | "spinbutton"
                | "menuitem"
                | "menuitemcheckbox"
                | "menuitemradio"
                | "option"
                | "tab"
                | "treeitem"
                | "listbox"
                | "scrollbar"
        )
    )
}

pub(super) fn project(tree: &Value, view: View) -> (Vec<Value>, bool) {
    let mut rows = Vec::new();
    // Only identical text descendants are suppressed. Equal labels on separate
    // buttons, comments or table cells remain separate facts with their own refs.
    let mut pending = vec![(tree, None::<&str>)];
    let mut visited = 0;
    while let Some((node, parent_label)) = pending.pop() {
        if visited == 8192 {
            return (rows, false);
        }
        visited += 1;
        let name = node["name"].as_str().unwrap_or("");
        let is_control = control(node);
        let duplicate_text = matches!(node["role"].as_str(), Some("StaticText" | "InlineTextBox"))
            && parent_label == Some(name);
        let children = node["children"].as_array();
        let include = match view {
            View::Snapshot => true,
            View::Elements => is_control,
            View::Text => {
                !duplicate_text
                    && (!name.is_empty()
                        || node["value"].as_str().is_some_and(|v| !v.is_empty())
                        || node["description"].as_str().is_some_and(|v| !v.is_empty()))
                    && (is_control || node["role"] != "RootWebArea")
            }
        };
        if include {
            let mut row = Value::Object(
                node.as_object()
                    .into_iter()
                    .flatten()
                    .filter(|(key, _)| !matches!(key.as_str(), "children" | "value"))
                    .map(|(key, value)| (key.clone(), value.clone()))
                    .collect(),
            );
            if let Some(id) = row.as_object_mut().unwrap().remove("id") {
                row["ref"] = id;
            }
            // Password values never leave the device; ordinary values are draft evidence.
            if node["password"] != true && node["role"] != "password" {
                if let Some(value) = node.get("value") {
                    row["value"] = value.clone();
                }
            }
            if view == View::Text {
                append_text_rows(&row, &mut rows);
            } else {
                rows.push(row);
            }
        }
        if let Some(children) = children {
            let label = if include && !name.is_empty() {
                Some(name)
            } else {
                parent_label
            };
            pending.extend(children.iter().rev().map(|child| (child, label)));
        }
    }
    (rows, true)
}

fn append_text_rows(row: &Value, rows: &mut Vec<Value>) {
    let reference = row["ref"].as_str().unwrap_or("");
    let role = row["role"].as_str().unwrap_or("");
    let mut text = row["name"].as_str().unwrap_or("").to_owned();
    if let Some(value) = row["value"].as_str() {
        text.push_str(&format!(" value={}", json!(value)));
    }
    if let Some(url) = row["url"].as_str() {
        text.push_str(&format!(" <{url}>"));
    }
    if let Some(description) = row["description"]
        .as_str()
        .filter(|v| Some(*v) != row["name"].as_str())
    {
        text.push_str(&format!(" description={}", json!(description)));
    }
    for state in ["checked", "selected", "expanded", "disabled"] {
        if let Some(value) = row.get(state) {
            text.push_str(&format!(" {state}={value}"));
        }
    }
    // One long label must remain readable through continuation, rather than
    // being silently clipped by the Satellite's 8000-character string limit.
    let prefix = format!("[{reference}] {role}: ");
    let budget = 2000;
    let mut chars = text.chars().peekable();
    let mut continued = false;
    loop {
        let part: String = chars.by_ref().take(budget).collect();
        let marker = if continued { "(continued) " } else { "" };
        rows.push(json!({"ref":reference,"line":format!("{prefix}{marker}{part}")}));
        if chars.peek().is_none() {
            break;
        }
        continued = true;
    }
}

pub(super) struct Page {
    pub data: Value,
    pub end: usize,
    pub refs: Vec<String>,
    pub truncated: bool,
}

pub(super) fn page(rows: &[Value], view: View, offset: usize) -> Page {
    let mut end = offset;
    let mut size = 0;
    let mut bytes = 0;
    let mut truncated = false;
    let mut elements = Vec::new();
    let mut text = String::new();
    let mut refs = Vec::new();
    let row_limit = if view == View::Text { 512 } else { 128 };
    while end < rows.len() && end - offset < row_limit {
        let mut row = rows[end].clone();
        let cost = if view == View::Text {
            row["line"].as_str().unwrap_or("").chars().count() + 1
        } else {
            row.to_string().len()
        };
        let limit = if view == View::Text { 7800 } else { 24000 };
        let wire_cost = if view == View::Text {
            row["line"].to_string().len() + 1
        } else {
            cost
        };
        if end > offset && (size + cost > limit || bytes + wire_cost > 24000) {
            break;
        }
        if view != View::Text
            && (cost > limit
                || row
                    .as_object()
                    .unwrap()
                    .values()
                    .any(|value| value.as_str().is_some_and(|s| s.chars().count() > 8000)))
        {
            // Keep the reference and mark an oversized structured label honestly.
            // read_text supplies complete labels in separately resumable chunks.
            row = json!({"ref":row["ref"],"role":row["role"],
                "name":row["name"].as_str().unwrap_or("").chars().take(2000).collect::<String>(),
                "details_omitted":true});
            truncated = true;
        }
        if let Some(reference) = row["ref"].as_str() {
            refs.push(reference.to_owned());
        }
        if view == View::Text {
            if !text.is_empty() {
                text.push('\n');
            }
            text.push_str(row["line"].as_str().unwrap_or(""));
        } else {
            elements.push(row);
        }
        size += cost;
        bytes += wire_cost;
        end += 1;
    }
    let data = if view == View::Text {
        json!({"text":text})
    } else {
        json!({"elements":elements})
    };
    Page {
        data,
        end,
        refs,
        truncated,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn text_views_preserve_separate_equal_labels_and_named_containers() {
        let tree = json!({"id":"root","role":"RootWebArea","name":"Title","children":[
            {"id":"a","role":"StaticText","name":"Same"},
            {"id":"b","role":"StaticText","name":"Same"},
            {"id":"container","role":"paragraph","name":"ARIA-only label","children":[
                {"id":"empty","role":"generic","name":""}]}
        ]});
        let (rows, complete) = project(&tree, View::Text);
        assert!(complete);
        let text = page(&rows, View::Text, 0).data["text"]
            .as_str()
            .unwrap()
            .to_owned();
        assert!(text.contains("[a] StaticText: Same"));
        assert!(text.contains("[b] StaticText: Same"));
        assert!(text.contains("[container] paragraph: ARIA-only label"));
    }

    #[test]
    fn text_pages_bound_utf8_and_json_escaping_without_dropping_characters() {
        for content in ["🌸".repeat(10000), "\0\n\\\"".repeat(2500)] {
            let tree = json!({"id":"root","role":"RootWebArea","name":"Title","children":[
                {"id":"content","role":"StaticText","name":content}
            ]});
            let (rows, complete) = project(&tree, View::Text);
            assert!(complete);
            let mut offset = 0;
            let mut recovered = String::new();
            while offset < rows.len() {
                let result = page(&rows, View::Text, offset);
                assert!(result.end > offset);
                assert!(result.data.to_string().len() < 24500);
                assert!(result.data["text"].as_str().unwrap().chars().count() < 8000);
                assert!(!result.truncated);
                // Compare original chunks, keeping actual newline characters intact.
                for row in &rows[offset..result.end] {
                    let line = row["line"].as_str().unwrap();
                    let part = line.strip_prefix("[content] StaticText: ").unwrap();
                    recovered.push_str(part.strip_prefix("(continued) ").unwrap_or(part));
                }
                offset = result.end;
            }
            assert_eq!(recovered, content);
        }
    }
}
