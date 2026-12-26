// Clause-by-clause phonemes with the clause terminator, as Piper's
// espeakbridge gets them (espeak_TextToPhonemesWithTerminator is newer than 1.52).
#include "config.h"
#include <stddef.h>
#include <stdio.h>
#include <stdbool.h>
#include <espeak-ng/espeak_ng.h>
#include <espeak-ng/speak_lib.h>
#include <espeak-ng/encoding.h>
#include "dictionary.h"
#include "readclause.h"
#include "translate.h"

ESPEAK_API const char *sangam_TextToPhonemesWithTerminator(const void **textptr, int textmode, int phonememode, int *terminator)
{
	if (p_decoder == NULL)
		p_decoder = create_text_decoder();
	if (text_decoder_decode_string_multibyte(p_decoder, *textptr, translator->encoding, textmode) != ENS_OK)
		return NULL;
	TranslateClauseWithTerminator(translator, NULL, NULL, terminator);
	*textptr = text_decoder_get_buffer(p_decoder);
	return GetTranslatedPhonemeString(phonememode);
}
