# -*- coding: utf-8 -*-
"""
文档解析引擎 - Tika + OCR 多策略智能解析

解析策略:
  1. Tika 统一解析（需 Java 环境，覆盖 PDF/DOCX/PPT/XLS/图片等 50+ 格式）
  2. 纯 Python 降级解析（PyPDF2/python-docx/python-pptx/openpyxl）
  3. OCR 补充（EasyOCR，用于扫描版 PDF 和图片文件）
  4. 智能混合：Tika 结果为空或过短时自动触发 OCR fallback
"""

import os
import io
import logging
import tempfile
from typing import Optional, Dict, Any, List

from django.conf import settings

logger = logging.getLogger(__name__)

# ===== 依赖可用性检测 =====

TIKA_AVAILABLE = False
_tika_parser = None
try:
    import tika
    from tika import parser as tika_parser
    TIKA_AVAILABLE = True
    logger.info("Apache Tika 可用")
except ImportError:
    logger.info("Apache Tika (tika-python) 未安装，将使用纯 Python 解析")

PYPDF_AVAILABLE = False
try:
    from pypdf import PdfReader
    PYPDF_AVAILABLE = True
except ImportError:
    try:
        from PyPDF2 import PdfReader
        PYPDF_AVAILABLE = True
    except ImportError:
        pass

DOCX_AVAILABLE = False
try:
    import docx as python_docx
    DOCX_AVAILABLE = True
except ImportError:
    pass

PPTX_AVAILABLE = False
try:
    from pptx import Presentation
    PPTX_AVAILABLE = True
except ImportError:
    pass

OPENPYXL_AVAILABLE = False
try:
    import openpyxl
    OPENPYXL_AVAILABLE = True
except ImportError:
    pass

EASYOCR_AVAILABLE = False
try:
    import easyocr
    EASYOCR_AVAILABLE = True
except ImportError:
    pass

PIL_AVAILABLE = False
try:
    from PIL import Image
    PIL_AVAILABLE = True
except ImportError:
    pass


# ===== 文件类型映射 =====

EXTENSION_TO_DOC_TYPE = {
    '.pdf': 'pdf',
    '.doc': 'docx', '.docx': 'docx',
    '.ppt': 'pptx', '.pptx': 'pptx',
    '.xls': 'xlsx', '.xlsx': 'xlsx',
    '.txt': 'txt',
    '.md': 'md',
    '.csv': 'csv',
    '.rtf': 'rtf',
    '.html': 'html', '.htm': 'html',
    '.png': 'image', '.jpg': 'image', '.jpeg': 'image',
    '.gif': 'image', '.bmp': 'image', '.tiff': 'image', '.tif': 'image',
    '.webp': 'image',
}

IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.bmp', '.tiff', '.tif', '.webp'}

# 扩展后的文档类型选项（用于 RequirementDocument.document_type）
DOCUMENT_TYPE_CHOICES_EXTENDED = [
    ('pdf', 'PDF文档'),
    ('docx', 'Word文档'),
    ('pptx', 'PPT演示'),
    ('xlsx', 'Excel表格'),
    ('txt', '文本文档'),
    ('md', 'Markdown文档'),
    ('csv', 'CSV数据'),
    ('rtf', 'RTF文档'),
    ('html', 'HTML文档'),
    ('image', '图片文档'),
]


# ===== EasyOCR Reader 管理 =====

_easyocr_reader = None
_easyocr_languages = ['ch_sim', 'en']  # 简体中文 + 英文


def get_easyocr_reader(languages=None, use_gpu=False):
    """获取 EasyOCR reader 单例（延迟初始化）"""
    global _easyocr_reader
    if not EASYOCR_AVAILABLE:
        raise ImportError("EasyOCR 未安装")
    if _easyocr_reader is None:
        langs = languages or _easyocr_languages
        logger.info(f"初始化 EasyOCR reader (语言: {langs}, GPU: {use_gpu})...")
        _easyocr_reader = easyocr.Reader(langs, gpu=use_gpu)
        logger.info("EasyOCR reader 初始化完成")
    return _easyocr_reader


# ===== 解析引擎核心 =====

class DocumentParserEngine:
    """文档解析引擎 - 多策略智能解析"""

    # OCR 触发阈值：如果 PDF 文本提取结果字符数低于此值，判定为扫描件触发 OCR
    OCR_FALLBACK_THRESHOLD = 50

    @classmethod
    def parse(cls, file_path: str, doc_type: str = None) -> Dict[str, Any]:
        """
        智能解析文档，自动选择最优策略

        Args:
            file_path: 文件绝对路径
            doc_type: 文档类型（如 'pdf', 'docx', 'image' 等），None 时自动推断

        Returns:
            {
                'text': str,           # 提取的文本内容
                'method': str,         # 使用的解析方法 ('tika'|'python'|'ocr'|'hybrid')
                'page_count': int,     # 页数（PDF/PPT 等多页文档）
                'ocr_used': bool,      # 是否使用了 OCR
                'warnings': List[str], # 解析过程中的警告信息
                'metadata': dict,      # 文档元数据（作者、创建时间等）
            }
        """
        if doc_type is None:
            doc_type = cls._infer_doc_type(file_path)

        result = {
            'text': '',
            'method': 'unknown',
            'page_count': 0,
            'ocr_used': False,
            'warnings': [],
            'metadata': {},
        }

        # 策略1: 优先使用 Tika（如果可用）
        if TIKA_AVAILABLE:
            tika_result = cls._parse_with_tika(file_path)
            if tika_result['text'] and len(tika_result['text'].strip()) > 20:
                result = tika_result
                # 对 PDF 和图片：如果 Tika 结果过短，可能是扫描件，触发 OCR
                if doc_type == 'pdf' and len(result['text'].strip()) < cls.OCR_FALLBACK_THRESHOLD:
                    logger.info(f"Tika 提取结果过短 ({len(result['text'].strip())}字符)，判定为扫描版 PDF，触发 OCR")
                    ocr_text = cls._ocr_pdf(file_path)
                    if ocr_text:
                        result['text'] = f"[Tika提取]\n{result['text']}\n\n[OCR补充]\n{ocr_text}"
                        result['method'] = 'hybrid'
                        result['ocr_used'] = True
                elif doc_type == 'image' and len(result['text'].strip()) < cls.OCR_FALLBACK_THRESHOLD:
                    ocr_text = cls._ocr_image(file_path)
                    if ocr_text:
                        result['text'] = ocr_text
                        result['method'] = 'ocr'
                        result['ocr_used'] = True
                return result

        # 策略2: 纯 Python 解析
        python_result = cls._parse_with_python(file_path, doc_type)
        if python_result['text']:
            result = python_result
            # PDF 文本过短：扫描件 fallback OCR
            if doc_type == 'pdf' and len(result['text'].strip()) < cls.OCR_FALLBACK_THRESHOLD:
                logger.info(f"纯Python提取结果过短 ({len(result['text'].strip())}字符)，触发 OCR")
                ocr_text = cls._ocr_pdf(file_path)
                if ocr_text:
                    result['text'] = f"[文本提取]\n{result['text']}\n\n[OCR补充]\n{ocr_text}"
                    result['method'] = 'hybrid'
                    result['ocr_used'] = True
            # 图片文件直接 OCR
            elif doc_type == 'image':
                ocr_text = cls._ocr_image(file_path)
                if ocr_text:
                    result['text'] = ocr_text
                    result['method'] = 'ocr'
                    result['ocr_used'] = True
            return result

        # 策略3: 仅 OCR（Tika 和 Python 都失败时）
        if doc_type in ('pdf', 'image') and EASYOCR_AVAILABLE:
            if doc_type == 'pdf':
                ocr_text = cls._ocr_pdf(file_path)
            else:
                ocr_text = cls._ocr_image(file_path)
            if ocr_text:
                result['text'] = ocr_text
                result['method'] = 'ocr'
                result['ocr_used'] = True
                return result

        result['warnings'].append('所有解析策略均未能提取有效文本')
        return result

    @classmethod
    def _parse_with_tika(cls, file_path: str) -> Dict[str, Any]:
        """使用 Apache Tika 解析文档"""
        try:
            parsed = tika_parser.from_file(file_path)
            text = parsed.get('content', '') or ''
            metadata = parsed.get('metadata', {}) or {}

            result = {
                'text': text.strip(),
                'method': 'tika',
                'page_count': 0,
                'ocr_used': False,
                'warnings': [],
                'metadata': cls._normalize_metadata(metadata),
            }

            # 尝试从 metadata 获取页数
            page_count_meta = metadata.get('xmpTPg:NPages', metadata.get('Page-Count', None))
            if page_count_meta:
                try:
                    result['page_count'] = int(page_count_meta)
                except (ValueError, TypeError):
                    pass

            return result
        except Exception as e:
            logger.warning(f"Tika 解析失败: {e}")
            return {'text': '', 'method': 'tika', 'page_count': 0,
                    'ocr_used': False, 'warnings': [f'Tika解析失败: {e}'], 'metadata': {}}

    @classmethod
    def _parse_with_python(cls, file_path: str, doc_type: str) -> Dict[str, Any]:
        """纯 Python 解析（不依赖 Java/Tika）"""
        result = {
            'text': '',
            'method': 'python',
            'page_count': 0,
            'ocr_used': False,
            'warnings': [],
            'metadata': {},
        }

        try:
            if doc_type == 'pdf':
                text, pages = cls._extract_pdf_python(file_path)
                result['text'] = text
                result['page_count'] = pages
            elif doc_type == 'docx':
                result['text'] = cls._extract_docx_python(file_path)
            elif doc_type == 'pptx':
                text, pages = cls._extract_pptx_python(file_path)
                result['text'] = text
                result['page_count'] = pages
            elif doc_type == 'xlsx':
                result['text'] = cls._extract_xlsx_python(file_path)
            elif doc_type == 'csv':
                result['text'] = cls._extract_csv_python(file_path)
            elif doc_type in ('txt', 'md'):
                result['text'] = cls._extract_txt_python(file_path)
            elif doc_type == 'html':
                result['text'] = cls._extract_html_python(file_path)
            elif doc_type == 'rtf':
                result['text'] = cls._extract_txt_python(file_path)
                result['warnings'].append('RTF 格式使用文本解析，可能丢失格式信息')
            elif doc_type == 'image':
                result['text'] = ''  # 图片需要 OCR，纯 Python 无法提取
                result['warnings'].append('图片文件需要 OCR 解析，纯Python模式不可用')
            else:
                result['warnings'].append(f'不支持的文档类型: {doc_type}')
        except Exception as e:
            logger.error(f"纯Python解析失败 ({doc_type}): {e}")
            result['warnings'].append(f'解析失败: {e}')

        return result

    # ===== PDF 解析 =====

    @classmethod
    def _extract_pdf_python(cls, file_path: str) -> tuple:
        """纯 Python PDF 文本提取"""
        if not PYPDF_AVAILABLE:
            return '', 0
        try:
            text = ''
            page_count = 0
            with open(file_path, 'rb') as f:
                reader = PdfReader(f)
                page_count = len(reader.pages)
                for page in reader.pages:
                    page_text = page.extract_text() or ''
                    text += page_text + '\n'
            return text.strip(), page_count
        except Exception as e:
            logger.error(f"PDF Python 解析失败: {e}")
            return '', 0

    @classmethod
    def _ocr_pdf(cls, file_path: str) -> str:
        """OCR 识别 PDF（逐页渲染为图片后 OCR）"""
        if not EASYOCR_AVAILABLE or not PIL_AVAILABLE:
            logger.warning("OCR 不可用（EasyOCR 或 Pillow 未安装）")
            return ''

        try:
            # 使用 pdf2image 或 PyPDF2 + Pillow 渲染
            # pdf2image 需要 poppler，可能不可用，降级为仅 OCR 可提取的部分
            try:
                from pdf2image import convert_from_path
                images = convert_from_path(file_path, dpi=200)
                reader = get_easyocr_reader()
                full_text = ''
                for img in images:
                    img_array = cls._preprocess_image_for_ocr(img)
                    results = reader.readtext(img_array)
                    page_text = ' '.join([r[1] for r in results if float(r[2]) >= 0.3])
                    full_text += page_text + '\n'
                return full_text.strip()
            except ImportError:
                logger.info("pdf2image 未安装，使用 EasyOCR 直接尝试 PDF")
                # 直接让 EasyOCR 读取 PDF 的图像内容
                reader = get_easyocr_reader()
                results = reader.readtext(file_path)
                text = ' '.join([r[1] for r in results if float(r[2]) >= 0.3])
                return text.strip()
        except Exception as e:
            logger.error(f"PDF OCR 失败: {e}")
            return ''

    # ===== DOCX 解析 =====

    @classmethod
    def _extract_docx_python(cls, file_path: str) -> str:
        """提取 Word 文档文本（含表格）"""
        if not DOCX_AVAILABLE:
            return ''
        try:
            doc = python_docx.Document(file_path)
            text_parts = []

            # 提取段落
            for para in doc.paragraphs:
                if para.text.strip():
                    text_parts.append(para.text)

            # 提取表格
            for table in doc.tables:
                for row in table.rows:
                    row_text = ' | '.join([cell.text.strip() for cell in row.cells])
                    if row_text.strip():
                        text_parts.append(row_text)

            return '\n'.join(text_parts).strip()
        except Exception as e:
            logger.error(f"DOCX Python 解析失败: {e}")
            return ''

    # ===== PPTX 解析 =====

    @classmethod
    def _extract_pptx_python(cls, file_path: str) -> tuple:
        """提取 PPT 演示文稿文本"""
        if not PPTX_AVAILABLE:
            return '', 0
        try:
            prs = Presentation(file_path)
            text_parts = []
            for slide in prs.slides:
                slide_texts = []
                for shape in slide.shapes:
                    if shape.has_text_frame:
                        for para in shape.text_frame.paragraphs:
                            if para.text.strip():
                                slide_texts.append(para.text)
                    if shape.has_table:
                        for row in shape.table.rows:
                            row_text = ' | '.join([cell.text.strip() for cell in row.cells])
                            if row_text.strip():
                                slide_texts.append(row_text)
                if slide_texts:
                    text_parts.append('\n'.join(slide_texts))
            return '\n\n'.join(text_parts).strip(), len(prs.slides)
        except Exception as e:
            logger.error(f"PPTX Python 解析失败: {e}")
            return '', 0

    # ===== XLSX 解析 =====

    @classmethod
    def _extract_xlsx_python(cls, file_path: str) -> str:
        """提取 Excel 表格文本"""
        if not OPENPYXL_AVAILABLE:
            return ''
        try:
            wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
            text_parts = []
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                sheet_text = f"[Sheet: {sheet_name}]\n"
                for row in ws.iter_rows(max_row=100, values_only=True):
                    row_text = ' | '.join([str(cell) if cell is not None else '' for cell in row])
                    if row_text.strip(' | '):
                        sheet_text += row_text + '\n'
                text_parts.append(sheet_text)
            wb.close()
            return '\n\n'.join(text_parts).strip()
        except Exception as e:
            logger.error(f"XLSX Python 解析失败: {e}")
            return ''

    # ===== CSV 解析 =====

    @classmethod
    def _extract_csv_python(cls, file_path: str) -> str:
        """提取 CSV 数据文本"""
        import csv
        try:
            # 尝试多种编码
            for encoding in ('utf-8', 'gbk', 'latin-1'):
                try:
                    with open(file_path, 'r', encoding=encoding) as f:
                        reader = csv.reader(f)
                        rows = [row for row in reader]
                        if rows:
                            return '\n'.join([' | '.join(row) for row in rows[:200]])
                    break
                except UnicodeDecodeError:
                    continue
            return ''
        except Exception as e:
            logger.error(f"CSV 解析失败: {e}")
            return ''

    # ===== TXT/MD 解析 =====

    @classmethod
    def _extract_txt_python(cls, file_path: str) -> str:
        """提取文本文件内容"""
        for encoding in ('utf-8', 'gbk', 'latin-1'):
            try:
                with open(file_path, 'r', encoding=encoding) as f:
                    return f.read().strip()
            except UnicodeDecodeError:
                continue
        return ''

    # ===== HTML 解析 =====

    @classmethod
    def _extract_html_python(cls, file_path: str) -> str:
        """提取 HTML 文件文本"""
        try:
            from bs4 import BeautifulSoup
            with open(file_path, 'r', encoding='utf-8') as f:
                soup = BeautifulSoup(f.read(), 'html.parser')
                # 移除 script 和 style
                for tag in soup(['script', 'style']):
                    tag.decompose()
                return soup.get_text(separator='\n', strip=True)
        except Exception as e:
            logger.error(f"HTML 解析失败: {e}")
            return cls._extract_txt_python(file_path)

    # ===== 图片 OCR =====

    @classmethod
    def _ocr_image(cls, file_path: str) -> str:
        """OCR 识别图片文件"""
        if not EASYOCR_AVAILABLE or not PIL_AVAILABLE:
            logger.warning("OCR 不可用")
            return ''
        try:
            img = Image.open(file_path)
            img_array = cls._preprocess_image_for_ocr(img)
            reader = get_easyocr_reader()
            results = reader.readtext(img_array)
            text = ' '.join([r[1] for r in results if float(r[2]) >= 0.3])
            return text.strip()
        except Exception as e:
            logger.error(f"图片 OCR 失败: {e}")
            return ''

    # ===== 图片预处理 =====

    @classmethod
    def _preprocess_image_for_ocr(cls, img) -> Any:
        """图片预处理（放大 + 对比度增强）以提高 OCR 识别率"""
        import numpy as np

        if isinstance(img, Image.Image):
            if img.mode != 'RGB':
                img = img.convert('RGB')
            # 小图片放大
            width, height = img.size
            if width < 1000 or height < 500:
                scale = 2
                img = img.resize((width * scale, height * scale), Image.LANCZOS)
            from PIL import ImageEnhance
            img = ImageEnhance.Contrast(img).enhance(1.5)
            img_array = np.array(img)
        else:
            img_array = img

        return img_array

    # ===== 工具方法 =====

    @classmethod
    def _infer_doc_type(cls, file_path: str) -> str:
        """根据文件扩展名推断文档类型"""
        ext = os.path.splitext(file_path)[1].lower()
        return EXTENSION_TO_DOC_TYPE.get(ext, 'unknown')

    @classmethod
    def _normalize_metadata(cls, metadata: dict) -> dict:
        """规范化 Tika 元数据（简化嵌套结构）"""
        if not metadata:
            return {}
        normalized = {}
        for key, value in metadata.items():
            if isinstance(value, list):
                value = value[0] if len(value) == 1 else ', '.join(str(v) for v in value)
            normalized[key] = str(value) if value is not None else ''
        return normalized

    @classmethod
    def get_supported_formats(cls) -> Dict[str, List[str]]:
        """获取当前环境支持的文件格式"""
        formats = {
            'core': ['.pdf', '.doc', '.docx', '.txt', '.md'],
            'office_extra': [],
            'image': [],
            'ocr': [],
        }
        if PPTX_AVAILABLE or TIKA_AVAILABLE:
            formats['office_extra'].extend(['.ppt', '.pptx'])
        if OPENPYXL_AVAILABLE or TIKA_AVAILABLE:
            formats['office_extra'].extend(['.xls', '.xlsx'])
        formats['office_extra'].extend(['.csv', '.html', '.htm', '.rtf'])
        if PIL_AVAILABLE:
            formats['image'].extend(list(IMAGE_EXTENSIONS))
        if EASYOCR_AVAILABLE:
            formats['ocr'].extend(list(IMAGE_EXTENSIONS))
            formats['ocr'].append('.pdf (扫描版)')
        return formats

    @classmethod
    def get_engine_status(cls) -> Dict[str, Any]:
        """获取解析引擎状态信息"""
        return {
            'tika_available': TIKA_AVAILABLE,
            'pypdf_available': PYPDF_AVAILABLE,
            'docx_available': DOCX_AVAILABLE,
            'pptx_available': PPTX_AVAILABLE,
            'openpyxl_available': OPENPYXL_AVAILABLE,
            'easyocr_available': EASYOCR_AVAILABLE,
            'pil_available': PIL_AVAILABLE,
            'supported_formats': cls.get_supported_formats(),
            'ocr_languages': _easyocr_languages,
        }
