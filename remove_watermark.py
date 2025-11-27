#!/usr/bin/env python3
"""
PDF水印智能删除工具

基于内容流分析的水印检测和删除方法：
1. 自动检测固定大小的重复内容流（疑似水印）
2. 提取样本供用户确认
3. 精确删除水印流，保留正文、图片、表格

"""

import pikepdf
import fitz  # PyMuPDF，用于文本提取和验证
import argparse
import sys
from collections import Counter
from pathlib import Path


class WatermarkAnalyzer:
    """水印分析器"""

    def __init__(self, pdf_path, sample_pages=20):
        """
        初始化分析器

        参数:
            pdf_path: PDF文件路径
            sample_pages: 采样页数（用于分析）
        """
        self.pdf_path = pdf_path
        self.sample_pages = sample_pages
        self.stream_patterns = None

    def analyze(self):
        """
        分析PDF，找出疑似水印的内容流

        返回:
            dict: 包含流位置、大小等信息的字典
        """
        print(f"📊 分析PDF: {self.pdf_path}")

        pdf = pikepdf.Pdf.open(self.pdf_path)
        total_pages = len(pdf.pages)

        print(f"   总页数: {total_pages}")
        print(f"   采样页数: {min(self.sample_pages, total_pages)}\n")

        # 收集所有页面的内容流信息
        stream_patterns = []  # [(流索引, 流大小), ...]

        for page_num in range(min(self.sample_pages, total_pages)):
            page = pdf.pages[page_num]

            if '/Contents' not in page:
                continue

            contents = page['/Contents']

            if not isinstance(contents, pikepdf.Array):
                continue

            # 记录每个流的大小
            page_streams = []
            for idx, stream_ref in enumerate(contents):
                try:
                    data = bytes(stream_ref)
                    page_streams.append((idx, len(data)))
                except:
                    page_streams.append((idx, 0))

            stream_patterns.append(page_streams)

        pdf.close()

        # 分析流模式
        print("🔍 内容流模式分析:")

        if not stream_patterns:
            print("   ❌ 未找到有效的内容流")
            return None

        # 计算每个位置的流大小分布
        num_streams = max(len(sp) for sp in stream_patterns) if stream_patterns else 0

        watermark_candidates = []

        for stream_idx in range(num_streams):
            # 收集该位置所有页面的流大小
            sizes = []
            for page_streams in stream_patterns:
                for idx, size in page_streams:
                    if idx == stream_idx:
                        sizes.append(size)
                        break

            if not sizes:
                continue

            size_counter = Counter(sizes)
            most_common_size, count = size_counter.most_common(1)[0]

            # 优化：如果有大小非常接近的（±50 bytes），合并统计
            # 这样可以处理3739/3741这种情况
            similar_sizes = [s for s in sizes if abs(s - most_common_size) <= 50]
            merged_count = len(similar_sizes)
            merged_consistency = merged_count / len(stream_patterns) * 100

            # 如果这个位置的流在大多数页面中大小相同（或相近），且不为0，可能是水印
            if merged_count >= len(stream_patterns) * 0.7 and most_common_size > 100:
                consistency = merged_consistency

                print(f"\n   流位置 {stream_idx + 1}:")
                print(f"      最常见大小: {most_common_size} bytes")
                print(f"      一致性: {consistency:.1f}% ({merged_count}/{len(stream_patterns)} 页)")
                if merged_count > count:
                    print(f"      (合并±50bytes内的相近大小: {size_counter.most_common(3)})")

                if consistency >= 70:  # 70%以上一致性（已合并相近大小）
                    print(f"      ⚠️  疑似水印流！")
                    watermark_candidates.append({
                        'index': stream_idx,
                        'size': most_common_size,
                        'size_range': (most_common_size - 50, most_common_size + 50),  # 允许范围
                        'consistency': consistency,
                        'pages': merged_count
                    })

        if not watermark_candidates:
            print("\n   ✅ 未发现固定大小的重复流（可能无水印）")
            return None

        self.stream_patterns = watermark_candidates
        return watermark_candidates

    def extract_stream_sample(self, stream_index, num_samples=3):
        """
        提取指定流的文本样本

        参数:
            stream_index: 流索引
            num_samples: 提取的样本页数

        返回:
            list: 文本样本列表
        """
        doc = fitz.open(self.pdf_path)
        pdf = pikepdf.Pdf.open(self.pdf_path)

        samples = []

        for page_num in range(min(num_samples, len(pdf.pages))):
            page = pdf.pages[page_num]

            if '/Contents' not in page:
                continue

            contents = page['/Contents']

            if not isinstance(contents, pikepdf.Array):
                continue

            if stream_index >= len(contents):
                continue

            # 提取该流的原始数据
            try:
                stream_data = bytes(contents[stream_index])

                # 尝试提取文本（需要用PyMuPDF重新解析）
                # 这里我们简单地显示原始数据的一部分
                preview = stream_data[:200].decode('utf-8', errors='ignore')

                # 或者通过PyMuPDF获取页面所有文本
                page_text = doc[page_num].get_text()

                samples.append({
                    'page': page_num + 1,
                    'size': len(stream_data),
                    'preview': preview.replace('\n', ' ')[:100],
                    'has_chinese': any('\u4e00' <= c <= '\u9fff' for c in preview)
                })

            except Exception as e:
                continue

        pdf.close()
        doc.close()

        return samples


class WatermarkRemover:
    """水印删除器"""

    def __init__(self, pdf_path, output_path):
        """
        初始化删除器

        参数:
            pdf_path: 输入PDF路径
            output_path: 输出PDF路径
        """
        self.pdf_path = pdf_path
        self.output_path = output_path

    def remove(self, stream_indices, size_range=None, verify_keywords=None):
        """
        删除指定的内容流

        参数:
            stream_indices: 要删除的流索引列表
            size_range: (min, max) 只删除该大小范围内的流（可选）
            verify_keywords: 验证关键词列表（可选，用于额外验证）

        返回:
            dict: 包含统计信息的字典
        """
        print(f"\n🔧 开始删除水印...")
        print(f"   输入: {self.pdf_path}")
        print(f"   输出: {self.output_path}")
        print(f"   删除流索引: {stream_indices}")

        if size_range:
            print(f"   大小范围: {size_range[0]}-{size_range[1]} bytes")

        pdf = pikepdf.Pdf.open(self.pdf_path)
        total_pages = len(pdf.pages)

        success_count = 0
        skip_count = 0

        for page_num in range(total_pages):
            page = pdf.pages[page_num]

            if '/Contents' not in page:
                skip_count += 1
                continue

            contents = page['/Contents']

            if not isinstance(contents, pikepdf.Array):
                skip_count += 1
                continue

            # 检查是否有要删除的流
            new_contents = []
            deleted = False

            for idx, stream_ref in enumerate(contents):
                # 如果是要删除的流
                if idx in stream_indices:
                    # 如果指定了大小范围，检查大小
                    if size_range:
                        try:
                            data = bytes(stream_ref)
                            size = len(data)

                            if size_range[0] <= size <= size_range[1]:
                                # 删除（不添加到new_contents）
                                deleted = True
                                continue
                        except:
                            pass

                    else:
                        # 直接删除
                        deleted = True
                        continue

                # 保留这个流
                new_contents.append(stream_ref)

            # 更新页面内容
            if deleted and new_contents:
                page['/Contents'] = pikepdf.Array(new_contents)
                success_count += 1
            else:
                skip_count += 1

            # 进度显示
            if (page_num + 1) % 100 == 0:
                print(f"   处理进度: {page_num + 1}/{total_pages} 页")

        # 保存
        print(f"\n💾 保存PDF...")
        pdf.save(self.output_path, compress_streams=True)
        pdf.close()

        result = {
            'total': total_pages,
            'success': success_count,
            'skip': skip_count,
            'rate': success_count / total_pages * 100
        }

        print(f"\n✅ 完成！")
        print(f"   处理页数: {success_count}/{total_pages} ({result['rate']:.1f}%)")
        print(f"   输出文件: {self.output_path}")

        # 文件大小对比
        original_size = Path(self.pdf_path).stat().st_size / 1024 / 1024
        new_size = Path(self.output_path).stat().st_size / 1024 / 1024

        print(f"   原始大小: {original_size:.2f} MB")
        print(f"   新文件大小: {new_size:.2f} MB")
        print(f"   减小: {original_size - new_size:.2f} MB ({(1-new_size/original_size)*100:.1f}%)")

        return result


def verify_removal(original_pdf, cleaned_pdf, keywords=None):
    """
    验证水印是否被去除

    参数:
        original_pdf: 原始PDF路径
        cleaned_pdf: 清理后PDF路径
        keywords: 水印关键词列表（可选）

    返回:
        bool: 是否成功
    """
    print(f"\n🔍 验证水印去除效果...")

    doc1 = fitz.open(original_pdf)
    doc2 = fitz.open(cleaned_pdf)

    # 随机采样几页
    import random
    total_pages = min(len(doc1), len(doc2))
    sample_pages = random.sample(range(total_pages), min(5, total_pages))

    success_count = 0

    for page_num in sample_pages:
        page1 = doc1[page_num]
        page2 = doc2[page_num]

        text1 = page1.get_text()
        text2 = page2.get_text()

        # 检查图片
        blocks1 = page1.get_text("dict")["blocks"]
        blocks2 = page2.get_text("dict")["blocks"]

        images1 = [b for b in blocks1 if b['type'] == 1]
        images2 = [b for b in blocks2 if b['type'] == 1]

        # 如果提供了关键词，检查是否被删除
        if keywords:
            has_watermark1 = any(kw in text1 for kw in keywords)
            has_watermark2 = any(kw in text2 for kw in keywords)

            if has_watermark1 and not has_watermark2:
                success_count += 1
        else:
            # 检查字符数是否减少（水印被删除）
            if len(text2) < len(text1):
                success_count += 1

        # 检查图片完整性
        if len(images1) != len(images2):
            print(f"   ⚠️  第{page_num+1}页图片数量变化: {len(images1)} → {len(images2)}")

    doc1.close()
    doc2.close()

    print(f"   采样页数: {len(sample_pages)}")
    print(f"   水印去除成功: {success_count}/{len(sample_pages)}")

    return success_count >= len(sample_pages) * 0.8  # 80%成功率


def main():
    """主函数"""

    parser = argparse.ArgumentParser(
        description='PDF水印智能删除工具',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用示例:

  1. 自动分析并交互删除:
     python3 remove_watermark.py input.pdf -o output.pdf

  2. 指定要删除的流索引（跳过分析）:
     python3 remove_watermark.py input.pdf -o output.pdf --stream-index 2

  3. 指定流索引和大小范围:
     python3 remove_watermark.py input.pdf -o output.pdf --stream-index 2 --size-range 3700 3800

  4. 提供水印关键词进行验证:
     python3 remove_watermark.py input.pdf -o output.pdf --keywords "河南谷歌" "CP0088"

  5. 仅分析，不删除:
     python3 remove_watermark.py input.pdf --analyze-only
        """
    )

    parser.add_argument('input', help='输入PDF文件路径')
    parser.add_argument('-o', '--output', help='输出PDF文件路径（默认：input_clean.pdf）')
    parser.add_argument('--analyze-only', action='store_true', help='仅分析，不删除')
    parser.add_argument('--stream-index', type=int, nargs='+', help='要删除的流索引（从0开始）')
    parser.add_argument('--size-range', type=int, nargs=2, metavar=('MIN', 'MAX'),
                        help='流大小范围（只删除该范围内的流）')
    parser.add_argument('--keywords', nargs='+', help='水印关键词（用于验证）')
    parser.add_argument('--sample-pages', type=int, default=20, help='分析采样页数（默认20）')
    parser.add_argument('--yes', '-y', action='store_true', help='跳过确认，自动执行')

    args = parser.parse_args()

    # 检查输入文件
    if not Path(args.input).exists():
        print(f"❌ 错误：文件不存在: {args.input}")
        sys.exit(1)

    # 设置输出文件
    if not args.output:
        input_path = Path(args.input)
        args.output = str(input_path.parent / f"{input_path.stem}_clean{input_path.suffix}")

    print("="*60)
    print("🔧 PDF水印智能删除工具")
    print("="*60)

    # 步骤1：分析
    analyzer = WatermarkAnalyzer(args.input, sample_pages=args.sample_pages)
    candidates = analyzer.analyze()

    if args.analyze_only:
        print("\n✅ 分析完成（仅分析模式）")
        sys.exit(0)

    # 如果没有找到候选，退出
    if not candidates and not args.stream_index:
        print("\n✅ 未发现疑似水印的内容流")
        sys.exit(0)

    # 步骤2：确定要删除的流
    if args.stream_index:
        # 用户指定
        stream_indices = args.stream_index
        print(f"\n✅ 使用用户指定的流索引: {stream_indices}")
    else:
        # 使用分析结果
        stream_indices = [c['index'] for c in candidates]

        print(f"\n📋 建议删除的流:")
        for c in candidates:
            print(f"   流 {c['index'] + 1} (索引={c['index']}): "
                  f"{c['size']} bytes, 一致性={c['consistency']:.1f}%")

        # 提取样本
        print(f"\n📝 流样本预览:")
        for idx in stream_indices:
            samples = analyzer.extract_stream_sample(idx, num_samples=2)
            if samples:
                print(f"\n   流 {idx + 1} 样本:")
                for s in samples:
                    print(f"      第{s['page']}页: {s['preview'][:60]}...")

        # 确认
        if not args.yes:
            response = input(f"\n确认删除这些流? [y/N]: ")
            if response.lower() not in ['y', 'yes']:
                print("❌ 已取消")
                sys.exit(0)

    # 步骤3：删除
    size_range = tuple(args.size_range) if args.size_range else None

    remover = WatermarkRemover(args.input, args.output)
    result = remover.remove(
        stream_indices=stream_indices,
        size_range=size_range,
        verify_keywords=args.keywords
    )

    # 步骤4：验证
    if args.keywords:
        verify_removal(args.input, args.output, keywords=args.keywords)

    print("\n" + "="*60)
    print("🎉 全部完成！")
    print("="*60)
    print(f"\n请检查输出文件: {args.output}")
    print("建议手动打开PDF确认效果")


if __name__ == "__main__":
    main()
