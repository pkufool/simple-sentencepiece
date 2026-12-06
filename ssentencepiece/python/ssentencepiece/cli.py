# Copyright      2025 Wei Kang (wkang@pku.edu.cn)
#
# See ../../../LICENSE for clarification regarding multiple authors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.


import click
import logging
import sys
import tempfile

from pathlib import Path
from ssentencepiece import Ssentencepiece
from ssentencepiece.byte_utils import byte_encode

try:
    import sentencepiece as spm

    has_sentencepiece = True
except ImportError:
    has_sentencepiece = False


@click.group()
def cli():
    """
    The shell entry point to ssentencepiece.
    """
    logging.basicConfig(
        format="%(asctime)s %(levelname)s [%(filename)s:%(lineno)d] %(message)s",
        level=logging.INFO,
    )


@cli.command(name="export")
@click.option(
    "--model",
    type=str,
    required=True,
    help="The path to the bpe model (.model) or vocab file (.vocab).",
)
def export(model):
    """
    Export vocabulary and/or tokens from a BPE model or vocab file.

    For BPE models (trained with google's sentencepiece):
      - The vocabulary (.vocab) is exported (piece\\tscore format).
      - A .tokens file is also exported (piece\\tid format).

    For vocab files (already in simple-sentencepiece format):
      - Only the .tokens file is exported (piece\\tid format), since the
        vocab file already exists.
    """
    is_bpe_model = model.endswith(".model")

    if is_bpe_model:
        if not has_sentencepiece:
            raise click.ClickException(
                "sentencepiece is required to export from a BPE model. "
                "Run: pip install sentencepiece"
            )
        vocab_file = model.replace(".model", ".vocab")
        tokens_file = model.replace(".model", ".tokens")

        sp = spm.SentencePieceProcessor()
        sp.Load(model)

        # Export vocab (piece\tscore)
        vocabs = [sp.IdToPiece(i) for i in range(sp.GetPieceSize())]
        with open(vocab_file, "w") as vfile:
            for v in vocabs:
                id = sp.PieceToId(v)
                vfile.write(f"{v}\t{sp.GetScore(id)}\n")
        logging.info(f"Vocabulary file is written to {vocab_file}")

        # Export tokens (piece\tid)
        with open(tokens_file, "w") as tfile:
            for i in range(sp.GetPieceSize()):
                piece = sp.IdToPiece(i)
                tfile.write(f"{piece}\t{i}\n")
        logging.info(f"Tokens file is written to {tokens_file}")
    else:
        # Input is a vocab file, only export tokens
        tokens_file = model.replace(".vocab", ".tokens")
        sp = Ssentencepiece(model)
        with open(tokens_file, "w") as tfile:
            for i in range(sp.vocab_size()):
                piece = sp.id_to_piece(i)
                tfile.write(f"{piece}\t{i}\n")
        logging.info(f"Tokens file is written to {tokens_file}")


@cli.command(name="train")
@click.option(
    "--output-dir",
    type=str,
    required=True,
    help="The directory to store the trained model",
)
@click.option(
    "--texts",
    type=str,
    required=True,
    help="The path to the texts that will be used to train the model.",
)
@click.option(
    "--vocab-size",
    type=int,
    default=5000,
    help="The size of the vocabulary.",
)
@click.option(
    "--character-coverage",
    type=float,
    default=1.0,
    help="The character coverage for the model.",
)
@click.option(
    "--model-type",
    type=click.Choice(["unigram", "char", "word"]),
    default="unigram",
    help="The type of the model.",
)
@click.option(
    "--input-sentence-size",
    type=int,
    default=100000000,
    help="The number of sentences to use for training.",
)
@click.option(
    "--byte-bpe",
    is_flag=True,
    default=False,
    help="Enable byte-level BPE for CJK and other multi-byte text.",
)
@click.option(
    "--byte-fallback",
    is_flag=True,
    default=False,
    help="Enable byte fallback: unknown characters are decomposed into UTF-8 "
    "byte tokens (<0x00>...<0xFF>). These 256 byte tokens are included "
    "in the vocabulary.",
)
@click.option(
    "--user-defined-symbols",
    type=str,
    default=None,
    help="Comma-separated list of additional user-defined symbols to add to the vocabulary. "
    "These are appended after the reserved symbols (<blk>, <sos>, <eos>, <pad>). "
    "Example: '<sep>,<cls>,<mask>'",
)
def train_bpe_model(
    output_dir,
    texts,
    vocab_size,
    character_coverage,
    model_type,
    input_sentence_size,
    byte_bpe,
    byte_fallback,
    user_defined_symbols,
):
    """
    Use the sentencepiece library to train a BPE model.
    The first 4 tokens are fixed to <blk>, <sos>, <eos>, <pad>.

    The reserved symbols (<blk>, <sos>, <eos>, <pad>) are always included
    and appear first. Additional user-defined symbols can be specified via
    --user-defined-symbols and are appended after the reserved ones.

    With --byte-fallback, 256 byte tokens (<0x00>...<0xFF>) are added to the
    vocabulary, so --vocab-size should include them.
    """
    if byte_bpe and byte_fallback:
        logging.warning(
            "--byte-fallback is not needed with --byte-bpe: byte-bpe already "
            "encodes text into bytes before training, so the <0xXX> fallback "
            "tokens will never be used (they still occupy 256 vocab slots)."
        )

    model_prefix = f"{output_dir}/{model_type}_{vocab_size}"

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Reserved symbols are always first in the vocabulary.
    # These are required by the downstream framework (e.g., k2/icefall)
    # and must not be reordered or removed.
    reserved_symbols = ["<blk>", "<sos>", "<eos>", "<pad>"]

    # Append any user-provided symbols after the reserved ones.
    all_user_defined_symbols = list(reserved_symbols)
    if user_defined_symbols:
        extra_symbols = [
            s.strip() for s in user_defined_symbols.split(",") if s.strip()
        ]
        all_user_defined_symbols.extend(extra_symbols)

    # unk_id is placed right after all user-defined symbols.
    # Without extra symbols, unk_id = 4 (i.e. len(reserved_symbols)).
    # With --user-defined-symbols, unk_id shifts accordingly.
    unk_id = len(all_user_defined_symbols)

    model_file = Path(model_prefix + ".vocab")
    if not model_file.is_file():
        if not has_sentencepiece:
            raise click.ClickException(
                "sentencepiece is required for train. Run: pip install sentencepiece"
            )
        train_input = texts
        if byte_bpe:
            byte_encoded_file = tempfile.NamedTemporaryFile(
                mode="w", suffix=".txt", delete=False
            )
            with open(texts, "r") as f:
                for line in f:
                    byte_encoded_file.write(byte_encode(line.strip()) + "\n")
            byte_encoded_file.close()
            train_input = byte_encoded_file.name
        spm.SentencePieceTrainer.train(
            input=train_input,
            vocab_size=vocab_size,
            model_type=model_type,
            model_prefix=model_prefix,
            input_sentence_size=input_sentence_size,
            character_coverage=character_coverage,
            user_defined_symbols=all_user_defined_symbols,
            unk_id=unk_id,
            bos_id=-1,
            eos_id=-1,
            byte_fallback=byte_fallback,
        )
        if byte_bpe:
            import os

            os.unlink(byte_encoded_file.name)

        # Export vocab in simple-sentencepiece format (piece\tscore)
        sp = spm.SentencePieceProcessor()
        sp.Load(model_prefix + ".model")
        vocab_file = model_prefix + ".vocab"
        with open(vocab_file, "w") as vfile:
            for i in range(sp.GetPieceSize()):
                piece = sp.IdToPiece(i)
                vfile.write(f"{piece}\t{sp.GetScore(i)}\n")
        logging.info(f"Vocabulary file is written to {vocab_file}")
    else:
        print(f"{model_file} exists - skipping")
        return


@cli.command(name="encode")
@click.option(
    "--model",
    type=str,
    required=True,
    help="The path to the bpe model or vocab file.",
)
@click.option(
    "--texts",
    type=str,
    help="The path to the texts to encode. If not provided, will read from stdin.",
)
@click.option(
    "--output-format",
    type=click.Choice(["piece", "id"]),
    default="piece",
    help="The output format, either piece or id.",
)
@click.option(
    "--output",
    type=str,
    help="The path to the output file. If not provided, will write to stdout.",
)
def encode_texts(model, texts, output_format, output):
    """
    Encode the texts to tokens or token ids.
    """
    sp = Ssentencepiece(model)
    if output:
        output = open(output, "w")
    else:
        output = sys.stdout

    out_type = int if output_format == "id" else str

    if texts:
        with open(texts, "r") as f:
            for sen in f:
                sen = sen.strip()
                r = sp.encode(sen, out_type=out_type)
                output.write(" ".join([str(rr) for rr in r]) + "\n")
    else:
        for sen in sys.stdin:
            sen = sen.strip()
            r = sp.encode(sen, out_type=out_type)
            output.write(" ".join([str(rr) for rr in r]) + "\n")


@cli.command(name="decode")
@click.option(
    "--model",
    type=str,
    required=True,
    help="The path to the bpe model or vocab file.",
)
@click.option(
    "--input",
    type=str,
    help="The path to the pieces/ids to decode. If not provided, will read from stdin.",
)
@click.option(
    "--input-format",
    type=click.Choice(["piece", "id"]),
    default="piece",
    help="The input format, either piece or id.",
)
@click.option(
    "--output",
    type=str,
    help="The path to the output file. If not provided, will write to stdout.",
)
def decode_pieces(model, input, input_format, output):
    """
    Decode the tokens or token ids to texts.
    tokens and token ids are separated by space.
    """
    sp = Ssentencepiece(model)
    if output:
        output = open(output, "w")
    else:
        output = sys.stdout

    if input:
        with open(input, "r") as f:
            for sen in f:
                sen = sen.strip().split()
                if input_format == "piece":
                    r = "".join(sen).replace("▁", " ").strip()
                else:
                    r = sp.decode([int(s) for s in sen])
                output.write(r + "\n")
    else:
        for sen in sys.stdin:
            sen = sen.strip().split()
            if input_format == "piece":
                r = "".join(sen).replace("▁", " ").strip()
            else:
                r = sp.decode([int(s) for s in sen])
            output.write(r + "\n")


@cli.command(name="combine")
@click.argument(
    "vocabs",
    nargs=-1,
    type=click.Path(exists=True, dir_okay=False, allow_dash=True),
)
@click.argument("output_vocab", type=click.Path(allow_dash=True))
def combine_models(vocabs, output_vocab):
    """
    Combine multiple bpe models into one.

    The same token in different vocabularies will be merged into one token (maximum score is selected).
    """
    special_tokens = {}
    byte_tokens = {}
    normal_tokens = {}
    for vocab in vocabs:
        with open(vocab, "r") as f:
            for index, line in enumerate(f):
                token, score = line.strip().split("\t")
                score = float(score)
                if token.startswith("<0x") and token.endswith(">"):
                    byte_tokens[token] = score
                elif token.startswith("<") and token.endswith(">"):
                    if token not in special_tokens:
                        special_tokens[token] = index
                    else:
                        special_tokens[token] = min(
                            special_tokens[token], index
                        )
                else:
                    if token not in normal_tokens:
                        normal_tokens[token] = score
                    else:
                        normal_tokens[token] = max(normal_tokens[token], score)

    with open(output_vocab, "w") as f:
        special_tokens = sorted(special_tokens.items(), key=lambda x: x[1])
        for token, _ in special_tokens:
            f.write(f"{token}\t{0}\n")
        byte_tokens = sorted(byte_tokens.items(), key=lambda x: x[0])
        for token, _ in byte_tokens:
            f.write(f"{token}\t{0}\n")
        normal_tokens = sorted(normal_tokens.items(), key=lambda x: x[0])
        for token, score in normal_tokens:
            f.write(f"{token}\t{score}\n")
