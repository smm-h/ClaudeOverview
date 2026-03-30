# Transcript Overlay -- Large File Support (Phase 8b)

Phase 8a (implemented) loads entire JSONL transcript files into memory. This works for files < 10MB, which covers the vast majority of sessions. Phase 8b adds support for large transcripts (10MB -- 1GB+) without loading everything into memory.

## Context

- Current code: `src/claude_overview/transcript/reader.py` and `src/claude_overview/widgets/transcript_overlay.py`
- `TranscriptReader.load()` currently reads the whole file into `self._lines: list[bytes]`
- Caching is already in place: 2000 msgspec summaries, 100 orjson full parses

## Problem

Long-running Claude sessions can produce transcript files well over 100MB. Loading these entirely into memory is wasteful and slow (~0.3s just to split lines for a 100MB file, plus memory for holding all raw bytes).

## Solution: Line Offset Index + Sliding Window

### 8b.1 Line Offset Index Builder

Scan the file once, recording the byte offset of each `\n`. This produces a `list[int]` of offsets that allows random access to any line by seeking to its offset.

- For a 100MB file: ~0.3s to build, index is ~1-2MB (one int per line)
- Store as `self._offsets: list[int]`

### 8b.2 Background Index Building

For files > 10MB, build the index in a `@work(thread=True)` Textual worker with a progress indicator shown in the transcript overlay. The overlay should show "Indexing transcript... X%" while the index builds, then switch to the message view.

### 8b.3 Sliding Window

Instead of holding all raw bytes in memory, only load lines around the current viewport:

- Open the file with `open(path, 'rb')` and keep the file handle
- To read line N: `f.seek(offsets[N])`, read until `offsets[N+1]`
- Load a window of ~200 lines around the viewport
- As the user scrolls, slide the window and parse newly visible lines

### 8b.4 Virtual Scrolling

The current overlay uses a `ScrollableContainer` with one `Static` widget per message. This doesn't scale to 100k+ messages. Options:

- **Textual's DataTable**: Already supports virtual scrolling internally (only renders visible rows). Could repurpose it for the transcript view.
- **Custom virtual list**: Build a widget that only mounts Static widgets for visible lines, recycling them on scroll.
- **Study Toolong**: The Textual team's [Toolong](https://github.com/Textualize/toolong) is a GB-scale TUI log viewer using mmap + virtual scrolling. Its approach is the gold standard reference.

## File Size Strategy

| File size | Strategy | Current status |
|---|---|---|
| < 1 MB | Load entirely into memory | Implemented (8a) |
| 1 -- 10 MB | Load all lines, parse lazily on demand | Implemented (8a) |
| 10 -- 100 MB | Line offset index + sliding window | This phase |
| > 100 MB | Same + background index building with progress | This phase |

## Files to Change

| File | Changes |
|---|---|
| `src/claude_overview/transcript/reader.py` | Add offset index builder, sliding window read methods, file handle management |
| `src/claude_overview/widgets/transcript_overlay.py` | Add progress indicator during indexing, switch to virtual scrolling for large files |

## Effort

Medium. The offset index and sliding window are straightforward. The main complexity is virtual scrolling -- either adapting DataTable or building a custom widget. Studying Toolong's approach first would save significant time.
