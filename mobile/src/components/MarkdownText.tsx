import React, { memo, useMemo } from 'react';
import {
  Linking,
  Platform,
  ScrollView,
  StyleSheet,
  Text,
  View,
  type TextStyle,
} from 'react-native';
import { useTheme } from '../theme/ThemeContext';

export interface MarkdownTextProps {
  readonly content: string;
  readonly textColor?: string;
  readonly fontSize?: number;
  readonly lineHeight?: number;
  readonly testID?: string;
}

type MarkdownBlock =
  | { readonly kind: 'heading'; readonly level: number; readonly text: string }
  | { readonly kind: 'code'; readonly language: string; readonly code: string }
  | { readonly kind: 'blockquote'; readonly lines: readonly string[] }
  | { readonly kind: 'list'; readonly ordered: boolean; readonly items: readonly { marker: string; text: string }[] }
  | { readonly kind: 'table'; readonly headers: readonly string[]; readonly rows: readonly (readonly string[])[] }
  | { readonly kind: 'hr' }
  | { readonly kind: 'paragraph'; readonly text: string };

type InlineToken =
  | { readonly kind: 'text'; readonly value: string }
  | { readonly kind: 'code'; readonly value: string }
  | { readonly kind: 'bold_italic'; readonly value: string }
  | { readonly kind: 'bold'; readonly value: string }
  | { readonly kind: 'italic'; readonly value: string }
  | { readonly kind: 'strike'; readonly value: string }
  | { readonly kind: 'link'; readonly label: string; readonly url: string };

const MONO_FONT = Platform.OS === 'ios' ? 'Menlo' : 'monospace';

function isSafeExternalUrl(raw: string): boolean {
  const trimmed = raw.trim().toLowerCase();
  return (
    trimmed.startsWith('https://') ||
    trimmed.startsWith('http://') ||
    trimmed.startsWith('mailto:')
  );
}

function splitTableRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '');
  return trimmed.split('|').map((cell) => cell.trim());
}

function isTableSeparatorLine(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.includes('-')) return false;
  return /^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?$/.test(trimmed);
}

export function parseMarkdownBlocks(raw: string): MarkdownBlock[] {
  const normalized = raw.replace(/\r\n/g, '\n');
  const lines = normalized.split('\n');
  const blocks: MarkdownBlock[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Fenced code block (```lang ... ```), safe while streaming unclosed blocks
    const fenceMatch = /^(`{3,}|~{3,})\s*([\w+-]*)\s*$/.exec(trimmed);
    if (fenceMatch) {
      const fenceChar = fenceMatch[1][0];
      const fenceLen = fenceMatch[1].length;
      const language = fenceMatch[2] || 'code';
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length) {
        const closeTrimmed = lines[i].trim();
        if (
          closeTrimmed.startsWith(fenceChar.repeat(fenceLen)) &&
          new RegExp(`^${fenceChar}{${fenceLen},}\\s*$`).test(closeTrimmed)
        ) {
          i += 1;
          break;
        }
        codeLines.push(lines[i]);
        i += 1;
      }
      blocks.push({ kind: 'code', language, code: codeLines.join('\n') });
      continue;
    }

    // Horizontal rule
    if (/^(?:[-*_]\s*){3,}$/.test(trimmed)) {
      blocks.push({ kind: 'hr' });
      i += 1;
      continue;
    }

    // Heading (# .. ####)
    const headingMatch = /^(#{1,4})\s+(.+?)\s*#*$/.exec(trimmed);
    if (headingMatch) {
      blocks.push({
        kind: 'heading',
        level: headingMatch[1].length,
        text: headingMatch[2],
      });
      i += 1;
      continue;
    }

    // Markdown table (header + separator + body rows)
    if (
      trimmed.includes('|') &&
      i + 1 < lines.length &&
      isTableSeparatorLine(lines[i + 1])
    ) {
      const headers = splitTableRow(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length) {
        const rowLine = lines[i].trim();
        if (!rowLine || !rowLine.includes('|')) break;
        rows.push(splitTableRow(lines[i]));
        i += 1;
      }
      blocks.push({ kind: 'table', headers, rows });
      continue;
    }

    // Blockquote
    if (/^>\s?/.test(trimmed)) {
      const quoteLines: string[] = [];
      while (i < lines.length && /^>\s?/.test(lines[i].trim())) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ''));
        i += 1;
      }
      blocks.push({ kind: 'blockquote', lines: quoteLines });
      continue;
    }

    // Unordered list
    if (/^[-*•]\s+/.test(trimmed)) {
      const items: { marker: string; text: string }[] = [];
      while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
        const text = lines[i].replace(/^\s*[-*•]\s+/, '').trim();
        items.push({ marker: '•', text });
        i += 1;
      }
      blocks.push({ kind: 'list', ordered: false, items });
      continue;
    }

    // Ordered list
    if (/^\d+[.)]\s+/.test(trimmed)) {
      const items: { marker: string; text: string }[] = [];
      while (i < lines.length) {
        const m = /^\s*(\d+)[.)]\s+(.*)$/.exec(lines[i]);
        if (!m) break;
        items.push({ marker: `${m[1]}.`, text: m[2].trim() });
        i += 1;
      }
      blocks.push({ kind: 'list', ordered: true, items });
      continue;
    }

    // Paragraph (consume consecutive non-block lines)
    const paraLines: string[] = [line];
    i += 1;
    while (i < lines.length) {
      const nextLine = lines[i];
      const nextTrimmed = nextLine.trim();
      if (
        !nextTrimmed ||
        /^(`{3,}|~{3,})/.test(nextTrimmed) ||
        /^#{1,4}\s+/.test(nextTrimmed) ||
        /^>\s?/.test(nextTrimmed) ||
        /^[-*•]\s+/.test(nextTrimmed) ||
        /^\d+[.)]\s+/.test(nextTrimmed) ||
        /^(?:[-*_]\s*){3,}$/.test(nextTrimmed) ||
        (nextTrimmed.includes('|') &&
          i + 1 < lines.length &&
          isTableSeparatorLine(lines[i + 1]))
      ) {
        break;
      }
      paraLines.push(nextLine);
      i += 1;
    }
    blocks.push({ kind: 'paragraph', text: paraLines.join('\n') });
  }

  return blocks;
}

const INLINE_PATTERN =
  /(`[^`\n]+`|\*\*\*[^*\n]+?\*\*\*|\*\*[^*\n]+?\*\*|__[^_\n]+?__|~~[^~\n]+?~~|\*[^*\n]+?\*|_[^_\n]+?_|\[[^\]\n]+\]\([^)\s\n]+\))/g;

export function parseInlineTokens(text: string): InlineToken[] {
  const tokens: InlineToken[] = [];
  let lastIndex = 0;
  INLINE_PATTERN.lastIndex = 0;

  let match = INLINE_PATTERN.exec(text);
  while (match !== null) {
    if (match.index > lastIndex) {
      tokens.push({ kind: 'text', value: text.slice(lastIndex, match.index) });
    }
    const raw = match[0];
    if (raw.startsWith('`') && raw.endsWith('`') && raw.length >= 2) {
      tokens.push({ kind: 'code', value: raw.slice(1, -1) });
    } else if (raw.startsWith('***') && raw.endsWith('***') && raw.length >= 6) {
      tokens.push({ kind: 'bold_italic', value: raw.slice(3, -3) });
    } else if (
      ((raw.startsWith('**') && raw.endsWith('**')) ||
        (raw.startsWith('__') && raw.endsWith('__'))) &&
      raw.length >= 4
    ) {
      tokens.push({ kind: 'bold', value: raw.slice(2, -2) });
    } else if (raw.startsWith('~~') && raw.endsWith('~~') && raw.length >= 4) {
      tokens.push({ kind: 'strike', value: raw.slice(2, -2) });
    } else if (
      ((raw.startsWith('*') && raw.endsWith('*')) ||
        (raw.startsWith('_') && raw.endsWith('_'))) &&
      raw.length >= 2
    ) {
      tokens.push({ kind: 'italic', value: raw.slice(1, -1) });
    } else if (raw.startsWith('[')) {
      const linkMatch = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(raw);
      if (linkMatch) {
        tokens.push({ kind: 'link', label: linkMatch[1], url: linkMatch[2] });
      } else {
        tokens.push({ kind: 'text', value: raw });
      }
    } else {
      tokens.push({ kind: 'text', value: raw });
    }

    lastIndex = match.index + raw.length;
    match = INLINE_PATTERN.exec(text);
  }

  if (lastIndex < text.length) {
    tokens.push({ kind: 'text', value: text.slice(lastIndex) });
  }

  return tokens;
}

export const MarkdownText = memo(function MarkdownText({
  content,
  textColor,
  fontSize,
  lineHeight,
  testID = 'markdown-message',
}: MarkdownTextProps): React.ReactElement {
  const { tokens } = useTheme();
  const baseColor = textColor ?? tokens.colors.pulseBubbleText;
  const baseFontSize = fontSize ?? tokens.typography.size.md;
  const baseLineHeight = lineHeight ?? tokens.typography.lineHeight.md;

  const blocks = useMemo(() => parseMarkdownBlocks(content), [content]);

  const baseTextStyle: TextStyle = useMemo(
    () => ({
      color: baseColor,
      fontSize: baseFontSize,
      lineHeight: baseLineHeight,
    }),
    [baseColor, baseFontSize, baseLineHeight],
  );

  const renderInline = (text: string, keyPrefix: string, extraStyle?: TextStyle) => {
    const inlineTokens = parseInlineTokens(text);
    return inlineTokens.map((tok, idx) => {
      const key = `${keyPrefix}-${idx}`;
      switch (tok.kind) {
        case 'code':
          return (
            <Text
              key={key}
              style={[
                styles.inlineCode,
                {
                  color: tokens.colors.accent,
                  backgroundColor: tokens.colors.surfaceSubtle,
                  fontSize: Math.max(12, baseFontSize - 1.5),
                },
                extraStyle,
              ]}
            >
              {` ${tok.value} `}
            </Text>
          );
        case 'bold_italic':
          return (
            <Text key={key} style={[styles.boldItalic, extraStyle]}>
              {tok.value}
            </Text>
          );
        case 'bold':
          return (
            <Text key={key} style={[styles.bold, extraStyle]}>
              {tok.value}
            </Text>
          );
        case 'italic':
          return (
            <Text key={key} style={[styles.italic, extraStyle]}>
              {tok.value}
            </Text>
          );
        case 'strike':
          return (
            <Text key={key} style={[styles.strike, extraStyle]}>
              {tok.value}
            </Text>
          );
        case 'link': {
          const safe = isSafeExternalUrl(tok.url);
          return (
            <Text
              key={key}
              accessibilityRole={safe ? 'link' : undefined}
              onPress={
                safe
                  ? () => {
                      void Linking.openURL(tok.url).catch(() => undefined);
                    }
                  : undefined
              }
              style={[
                styles.link,
                { color: tokens.colors.accent },
                extraStyle,
              ]}
            >
              {tok.label}
            </Text>
          );
        }
        case 'text':
        default:
          return (
            <Text key={key} style={extraStyle}>
              {tok.value}
            </Text>
          );
      }
    });
  };

  return (
    <View testID={testID} style={styles.container}>
      {blocks.map((block, index) => {
        const key = `md-block-${index}`;
        if (block.kind === 'heading') {
          const sizeBoost = block.level === 1 ? 5 : block.level === 2 ? 3 : block.level === 3 ? 1.5 : 0;
          return (
            <Text
              key={key}
              testID={`markdown-heading-${block.level}`}
              style={[
                styles.heading,
                {
                  color: tokens.colors.textPrimary,
                  fontSize: baseFontSize + sizeBoost,
                  lineHeight: Math.round((baseFontSize + sizeBoost) * 1.35),
                },
              ]}
            >
              {renderInline(block.text, key)}
            </Text>
          );
        }

        if (block.kind === 'code') {
          return (
            <View
              key={key}
              testID="markdown-code-block"
              style={[
                styles.codeBlock,
                {
                  backgroundColor: tokens.colors.surfaceSubtle,
                  borderColor: tokens.colors.glassBorder,
                },
              ]}
            >
              <View
                style={[
                  styles.codeBlockHeader,
                  { borderBottomColor: tokens.colors.divider },
                ]}
              >
                <Text
                  style={[
                    styles.codeBlockLang,
                    { color: tokens.colors.textMuted },
                  ]}
                >
                  {block.language}
                </Text>
              </View>
              <ScrollView
                horizontal
                showsHorizontalScrollIndicator={false}
                contentContainerStyle={styles.codeBlockScroll}
              >
                <Text
                  selectable
                  style={[
                    styles.codeBlockText,
                    { color: tokens.colors.textPrimary },
                  ]}
                >
                  {block.code}
                </Text>
              </ScrollView>
            </View>
          );
        }

        if (block.kind === 'blockquote') {
          return (
            <View
              key={key}
              testID="markdown-blockquote"
              style={[
                styles.blockquote,
                {
                  borderLeftColor: tokens.colors.accent,
                  backgroundColor: tokens.colors.surfaceSubtle,
                },
              ]}
            >
              <Text style={[baseTextStyle, { color: tokens.colors.textSecondary }]}>
                {renderInline(block.lines.join('\n'), key)}
              </Text>
            </View>
          );
        }

        if (block.kind === 'list') {
          return (
            <View key={key} testID="markdown-list" style={styles.list}>
              {block.items.map((item, itemIdx) => (
                <View key={`${key}-li-${itemIdx}`} style={styles.listRow}>
                  <Text
                    style={[
                      styles.listMarker,
                      {
                        color: tokens.colors.accent,
                        fontSize: baseFontSize,
                        lineHeight: baseLineHeight,
                      },
                    ]}
                  >
                    {item.marker}
                  </Text>
                  <Text style={[baseTextStyle, styles.listText]}>
                    {renderInline(item.text, `${key}-li-${itemIdx}`)}
                  </Text>
                </View>
              ))}
            </View>
          );
        }

        if (block.kind === 'table') {
          return (
            <ScrollView
              key={key}
              horizontal
              showsHorizontalScrollIndicator={false}
              style={[
                styles.tableWrap,
                {
                  borderColor: tokens.colors.glassBorder,
                  backgroundColor: tokens.colors.surfaceSubtle,
                },
              ]}
            >
              <View>
                <View
                  style={[
                    styles.tableRow,
                    styles.tableHeaderRow,
                    { borderBottomColor: tokens.colors.divider },
                  ]}
                >
                  {block.headers.map((header, hIdx) => (
                    <Text
                      key={`${key}-th-${hIdx}`}
                      style={[
                        styles.tableCell,
                        styles.tableHeaderCell,
                        { color: tokens.colors.textPrimary },
                      ]}
                    >
                      {renderInline(header, `${key}-th-${hIdx}`)}
                    </Text>
                  ))}
                </View>
                {block.rows.map((row, rIdx) => (
                  <View
                    key={`${key}-tr-${rIdx}`}
                    style={[
                      styles.tableRow,
                      rIdx < block.rows.length - 1
                        ? { borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: tokens.colors.divider }
                        : null,
                    ]}
                  >
                    {row.map((cell, cIdx) => (
                      <Text
                        key={`${key}-td-${rIdx}-${cIdx}`}
                        style={[styles.tableCell, { color: baseColor }]}
                      >
                        {renderInline(cell, `${key}-td-${rIdx}-${cIdx}`)}
                      </Text>
                    ))}
                  </View>
                ))}
              </View>
            </ScrollView>
          );
        }

        if (block.kind === 'hr') {
          return (
            <View
              key={key}
              style={[styles.hr, { backgroundColor: tokens.colors.divider }]}
            />
          );
        }

        return (
          <Text key={key} selectable style={baseTextStyle}>
            {renderInline(block.text, key)}
          </Text>
        );
      })}
    </View>
  );
});

const styles = StyleSheet.create({
  container: {
    gap: 8,
  },
  heading: {
    fontWeight: '700',
    letterSpacing: -0.2,
    marginTop: 4,
  },
  bold: {
    fontWeight: '700',
  },
  italic: {
    fontStyle: 'italic',
  },
  boldItalic: {
    fontWeight: '700',
    fontStyle: 'italic',
  },
  strike: {
    textDecorationLine: 'line-through',
  },
  link: {
    textDecorationLine: 'underline',
    fontWeight: '500',
  },
  inlineCode: {
    fontFamily: MONO_FONT,
    borderRadius: 5,
    overflow: 'hidden',
  },
  codeBlock: {
    borderRadius: 12,
    borderWidth: 1,
    overflow: 'hidden',
    marginVertical: 2,
  },
  codeBlockHeader: {
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  codeBlockLang: {
    fontFamily: MONO_FONT,
    fontSize: 11,
    fontWeight: '600',
    textTransform: 'lowercase',
  },
  codeBlockScroll: {
    paddingHorizontal: 12,
    paddingVertical: 10,
  },
  codeBlockText: {
    fontFamily: MONO_FONT,
    fontSize: 13,
    lineHeight: 20,
  },
  blockquote: {
    borderLeftWidth: 3,
    paddingLeft: 12,
    paddingRight: 10,
    paddingVertical: 6,
    borderRadius: 6,
  },
  list: {
    gap: 4,
  },
  listRow: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    gap: 8,
  },
  listMarker: {
    fontWeight: '700',
    minWidth: 16,
    textAlign: 'left',
  },
  listText: {
    flex: 1,
  },
  tableWrap: {
    borderRadius: 10,
    borderWidth: 1,
  },
  tableRow: {
    flexDirection: 'row',
  },
  tableHeaderRow: {
    borderBottomWidth: 1,
  },
  tableCell: {
    minWidth: 96,
    paddingHorizontal: 10,
    paddingVertical: 7,
    fontSize: 13,
    lineHeight: 19,
  },
  tableHeaderCell: {
    fontWeight: '700',
  },
  hr: {
    height: StyleSheet.hairlineWidth,
    marginVertical: 6,
  },
});
